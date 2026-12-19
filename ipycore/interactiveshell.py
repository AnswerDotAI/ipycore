"IPython's in-process cell execution with ContextVar isolation, in-memory history, and lazy jety."
# Copyright (C) 2001 Janko Hauser; 2001-2007 Fernando Perez;
# 2008-2011 The IPython Development Team. BSD-3-Clause.

import ast, asyncio, builtins, contextvars, inspect, sys, threading, tokenize, traceback, types
from contextlib import closing, contextmanager, nullcontext, suppress
from dataclasses import dataclass, field, replace
from io import StringIO
from types import ModuleType

from .compilerop import CachingCompiler
from .completion import complete_shell, inspect_magic, inspect_shell
from .display import _DisplayPubFacade, display
from .error import InputRejected, TryNext, UsageError
from .events import EventManager
from .extensions import ExtensionManager
from .formatters import DisplayFormatter
from .history import HistoryManager
from .inputtransformer2 import TransformerManager
from .install import install as install_shims
from .io import active_display_sink
from .magics import MagicsMixin
from .page import as_hook, display_page, page
from .payload import PayloadManager

__all__ = ['ExecutionContext', 'ExecutionInfo', 'ExecutionResult', 'InteractiveShell', 'get_ipython']


@dataclass
class ExecutionInfo:
    raw_cell: str
    store_history: bool
    silent: bool
    shell_futures: bool
    cell_id: str | None
    cell_meta: dict | None = None
    transformed_cell: str | None = None


@dataclass
class ExecutionResult:
    info: ExecutionInfo
    execution_count: int | None = None
    error_before_exec: BaseException | None = None
    error_in_exec: BaseException | None = None
    result: object = None
    traceback: list[str] | None = None

    @property
    def error(self) -> BaseException | None: return self.error_in_exec if self.error_in_exec is not None else self.error_before_exec

    @property
    def success(self): return self.error is None

    def raise_error(self):
        if self.error_before_exec is not None: raise self.error_before_exec
        if self.error_in_exec is not None: raise self.error_in_exec


@dataclass
class ExecutionContext:
    'Per-execution (or per-comm) state carried in a single ContextVar.'
    shell: 'InteractiveShell'
    session: object = None
    execution_count: int | None = None
    exec_result: ExecutionResult | None = None
    history_slot: int | None = None
    payloads: list = field(default_factory=list)
    inline_draw_called: bool = False
    _active: bool = True


_exec_ctx = contextvars.ContextVar('ipycore.exec_ctx', default=None)
_MISSING = object()
_builtin_lock = threading.Lock()
_builtin_depth = 0
_builtin_saved = _MISSING
_builtins_installed = False


def get_ipython():
    'Return the active InteractiveShell for the current execution context, or the default singleton instance.'
    if (ctx := _exec_ctx.get()) is not None: return ctx.shell
    return InteractiveShell._instance


class _HookChain:
    def __init__(self): self._chain = []

    def add(self, func, priority=50):
        self._chain.append((priority, len(self._chain), func))
        self._chain.sort(key=lambda x: (x[0], x[1]))

    def __call__(self, *args, **kwargs):
        for _, _, func in self._chain:
            try: return func(*args, **kwargs)
            except TryNext: continue
        raise TryNext


class _Hooks: pass


def _tokens_for_semicolon(src):
    'Tokenize transformed source once so per-expression semicolon suppression handles Unicode and multiline expressions.'
    if not src: return [], []
    lines = src.splitlines(keepends=True)
    toks = []
    try:
        for tok in tokenize.generate_tokens(StringIO(src).readline):
            if tok.type not in (tokenize.COMMENT, tokenize.NL, tokenize.ENCODING, tokenize.INDENT, tokenize.DEDENT): toks.append(tok)
    except (tokenize.TokenError, IndentationError): pass
    return lines, toks


def _followed_by_semicolon(node, lines, toks):
    ln, col = getattr(node, 'end_lineno', None), getattr(node, 'end_col_offset', None)
    if ln is None or col is None or ln < 1 or ln > len(lines): return False
    char_col = len(lines[ln - 1].encode('utf-8')[:col].decode('utf-8'))
    end_pos = (ln, char_col)
    for tok in toks:
        if tok.start < end_pos: continue
        if tok.type == tokenize.OP and tok.string == ')': continue
        return tok.type == tokenize.OP and tok.string == ';'
    return False


def _assign_expr(node):
    if isinstance(node, ast.Assign) and len(node.targets) == 1: target = node.targets[0]
    elif isinstance(node, (ast.AugAssign, ast.AnnAssign)): target = node.target
    else: return None
    if not isinstance(target, ast.Name): return None
    return ast.fix_missing_locations(ast.copy_location(ast.Expr(ast.Name(target.id, ast.Load())), node))


def _prepare_ast_nodes(nodelist, interactivity):
    nodelist = list(nodelist)
    if interactivity == 'last_expr_or_assign':
        if (expr := _assign_expr(nodelist[-1])) is not None: nodelist.append(expr)
        interactivity = 'last_expr'
    if interactivity == 'all': return nodelist, {i for i, n in enumerate(nodelist) if isinstance(n, ast.Expr)}
    if interactivity in ('last', 'last_expr'): return nodelist, {len(nodelist) - 1} if isinstance(nodelist[-1], ast.Expr) else set()
    if interactivity == 'none': return nodelist, set()
    raise ValueError(f'Interactivity was {interactivity!r}')


def _is_ipy_call(node, names):
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in names
        and isinstance(node.func.value, ast.Call) and isinstance(node.func.value.func, ast.Name)
        and node.func.value.func.id == 'get_ipython' and not node.func.value.args and not node.func.value.keywords)


class _AwaitMagics(ast.NodeTransformer):
    'Rewrite top-level and async-scope get_ipython().run_{line,cell}_magic calls to await their async forms.'
    def visit_FunctionDef(self, node): return node
    def visit_ClassDef(self, node): return node
    def visit_Lambda(self, node): return node

    def visit_Await(self, node):
        if _is_ipy_call(node.value, ('run_line_magic', 'run_cell_magic')): return node
        return self.generic_visit(node)

    def visit_Call(self, node):
        if _is_ipy_call(node, ('_amagic',)): return node
        if _is_ipy_call(node, ('run_line_magic', 'run_cell_magic')):
            node = self.generic_visit(node)
            node.func.attr += '_async'
            return ast.copy_location(ast.Await(node), node)
        return self.generic_visit(node)


class _StepInUserCode:
    'Drive an awaitable so synchronous steps run inside user_code() while awaits suspend outside it.'
    def __init__(self, awaitable, user_code): self.awaitable, self.user_code = awaitable, user_code

    def __await__(self):
        __tracebackhide__ = True
        if inspect.iscoroutine(self.awaitable): it = self.awaitable
        else:
            with self.user_code(): it = self.awaitable.__await__()
            if not hasattr(it, 'send'): return (yield from it)
        val, exc = None, None
        try:
            while True:
                try:
                    with self.user_code(): yielded = it.throw(exc) if exc is not None else it.send(val)
                except StopIteration as stop: return stop.value
                val, exc = None, None
                try: val = yield yielded
                except GeneratorExit:
                    if hasattr(it, 'close'): it.close()
                    raise
                except BaseException as e: exc = e
        finally:
            if hasattr(it, 'close'): it.close()


class InteractiveShell(MagicsMixin):
    display_formatter_class = DisplayFormatter
    ast_node_interactivity = 'last_expr'
    async_posts_events = True
    emit_cell_errors = True
    _instance = None

    def __init__(self, *,
        user_ns: dict | None = None, # Optional existing namespace dict
        user_module: ModuleType | None = None, # Optional module backing user_ns
        cache_size: int = 1000, # Maximum cached Out/_N results (0 disables output caching)
    ):
        self.user_module = user_module if user_module is not None else ModuleType('__main__')
        if user_ns is None: self.user_ns = self.user_global_ns = self.user_module.__dict__
        else:
            self.user_ns = self.user_global_ns = user_ns
            self.user_ns.setdefault('__name__', self.user_module.__name__)
        self.user_ns.update(__builtin__=builtins, __builtins__=builtins, get_ipython=get_ipython, display=display)
        self.user_ns_hidden = self.user_ns.copy()

        self._execution_count = 1
        self._last_execution_result = None
        self._default_session = None
        self._completer = None
        self.active_eventloop = None
        self.history_manager = HistoryManager(self, cache_size=cache_size)
        self.history_manager.bind_user_ns(self.user_ns, self.user_ns_hidden)
        self.payload_manager = PayloadManager(self)
        self.hooks = _Hooks()
        self.set_hook('show_in_pager', as_hook(display_page), 99)

        self.compile = CachingCompiler()
        self.input_transformer_manager = TransformerManager()
        self.input_transformers_cleanup = self.input_transformer_manager.cleanup_transforms
        self.events = EventManager(self)
        self.display_formatter = self.display_formatter_class()
        self.display_pub = _DisplayPubFacade()
        self.extension_manager = ExtensionManager(self)
        self.init_magics()

    @classmethod
    def initialized(cls): return cls._instance is not None or _exec_ctx.get() is not None

    @classmethod
    def instance(cls, *args, **kwargs):
        if (ctx := _exec_ctx.get()) is not None: return ctx.shell
        if cls._instance is None: cls._instance = cls(*args, **kwargs)
        return cls._instance

    @classmethod
    def clear_instance(cls): cls._instance = None

    def install(self):
        'Claim single-process application ownership: register IPython shims, singleton instance, __main__, and builtins.'
        global _builtins_installed, _builtin_saved
        install_shims()
        InteractiveShell._instance = self
        if self.user_module.__dict__ is self.user_ns: sys.modules[self.user_module.__name__] = self.user_module
        with _builtin_lock:
            builtins.get_ipython = get_ipython
            builtins.display = display
            _builtin_saved = get_ipython
            _builtins_installed = True
        return self

    def close(self):
        'Release singleton ownership and inline Matplotlib displayhook registration owned by this shell.'
        if InteractiveShell._instance is self: InteractiveShell._instance = None
        if self._inline_enabled and InteractiveShell._instance is None and (plt := sys.modules.get('matplotlib.pyplot')) is not None:
            self._inline_enabled = False
            with self.builtin_trap(), suppress(ValueError): plt.uninstall_repl_displayhook()

    def __enter__(self): return self
    def __exit__(self, *args): self.close()

    def _ctx(self):
        ctx = _exec_ctx.get()
        return ctx if ctx is not None and ctx.shell is self else None

    def publish_result(self,
        data: dict, # MIME-keyed result bundle
        metadata: dict | None = None, # Optional MIME-keyed metadata
        execution_count: int | None = None, # Execution count for the result (defaults to active execution_count)
    ):
        'Publish a preformatted execute_result bundle to the active IOSink without modifying history.'
        if not data: return
        ec = self.execution_count if execution_count is None else execution_count
        active_display_sink().result(data, metadata or {}, ec)

    def _handle_result(self, val, result):
        if val is None: return
        with self.user_code(): data, md = self.display_formatter.format(val)
        result.result = val
        ctx = self._ctx()
        slot = ctx.history_slot if ctx is not None else None
        self.history_manager.store_output(slot, val, data.get('text/plain') if data else None)
        if data: self.publish_result(data, md, result.execution_count)

    @property
    def execution_count(self):
        if (ctx := self._ctx()) is not None:
            if ctx.execution_count is not None: return ctx.execution_count
            if ctx.session is not None: return ctx.session.execution_count
        if self._default_session is not None: return self._default_session.execution_count
        return self._execution_count

    @execution_count.setter
    def execution_count(self, val):
        if (ctx := self._ctx()) is not None:
            if ctx.execution_count is not None: ctx.execution_count = val
            elif ctx.session is not None: ctx.session.execution_count = val
            else: self._execution_count = val
        elif self._default_session is not None: self._default_session.execution_count = val
        else: self._execution_count = val

    @property
    def last_execution_result(self):
        if (ctx := self._ctx()) is not None and ctx.session is not None: return ctx.session.last_execution_result
        if self._default_session is not None: return self._default_session.last_execution_result
        return self._last_execution_result

    @property
    def last_execution_succeeded(self):
        r = self.last_execution_result
        return True if r is None else r.success

    def get_ipython(self): return self

    def set_hook(self, name, hook, priority=50, str_key=None, re_key=None):
        chain = getattr(self.hooks, name, None)
        if chain is None:
            chain = _HookChain()
            setattr(self.hooks, name, chain)
        chain.add(types.MethodType(hook, self), priority)

    def enable_gui(self, gui=None): self.active_eventloop = gui

    def set_next_input(self, text: str, replace: bool = False):
        self.payload_manager.write_payload(dict(source='set_next_input', text=text, replace=bool(replace)), single=True)

    def guard_ast(self, code_ast): return nullcontext()
    def user_code(self): return nullcontext()

    @contextmanager
    def execution_context(self, *,
        session=None, # Session adapter owning execution_count and last_execution_result
        execution_count: int | None = None, # Wire execution count supplied by the kernel (omit for out-of-cell handlers)
    ):
        'Bind a fresh per-execution (or out-of-cell session) context.'
        ctx = ExecutionContext(shell=self, session=session, execution_count=execution_count)
        if session is not None and execution_count is not None: session.execution_count = execution_count
        tok = _exec_ctx.set(ctx)
        try: yield ctx
        finally:
            ctx._active = False
            _exec_ctx.reset(tok)

    @contextmanager
    def _run_context(self, outer, ec, result, slot):
        base = outer or ExecutionContext(shell=self)
        ctx = replace(base, execution_count=ec, exec_result=result, history_slot=slot, inline_draw_called=False, _active=True)
        tok = _exec_ctx.set(ctx)
        try: yield ctx
        finally:
            ctx._active = False
            _exec_ctx.reset(tok)

    @contextmanager
    def builtin_trap(self):
        'Ensure get_ipython() resolves to this shell safely across concurrent threads.'
        global _builtin_depth, _builtin_saved
        ctx = ExecutionContext(shell=self) if self._ctx() is None else None
        tok = _exec_ctx.set(ctx) if ctx is not None else None
        tracked = not _builtins_installed
        if tracked:
            with _builtin_lock:
                if _builtin_depth == 0:
                    _builtin_saved = getattr(builtins, 'get_ipython', _MISSING)
                    if _builtin_saved is not get_ipython: builtins.get_ipython = get_ipython
                _builtin_depth += 1
        try: yield
        finally:
            if ctx is not None:
                ctx._active = False
                _exec_ctx.reset(tok)
            if tracked:
                with _builtin_lock:
                    _builtin_depth -= 1
                    if _builtin_depth == 0 and _builtin_saved is not get_ipython:
                        if _builtin_saved is _MISSING:
                            if getattr(builtins, 'get_ipython', _MISSING) is get_ipython: del builtins.get_ipython
                        else: builtins.get_ipython = _builtin_saved

    def transform_cell(self, raw_cell):
        with self.user_code(): return self.input_transformer_manager.transform_cell(raw_cell)

    def check_complete(self, code: str): return self.input_transformer_manager.check_complete(code)

    def complete(self, code: str, cursor_pos: int | None = None): return complete_shell(self, code, cursor_pos, async_=False)

    async def acomplete(self, code: str, cursor_pos: int | None = None):
        res = complete_shell(self, code, cursor_pos, async_=True)
        return await res if inspect.isawaitable(res) else res

    def inspect(self, code: str, cursor_pos: int | None = None, detail_level: int = 0):
        return inspect_shell(self, code, cursor_pos, detail_level, async_=False)

    async def ainspect(self, code: str, cursor_pos: int | None = None, detail_level: int = 0):
        res = inspect_shell(self, code, cursor_pos, detail_level, async_=True)
        return await res if inspect.isawaitable(res) else res

    def _pinfo(self, line, detail_level=0):
        name = line.strip()
        if not name:
            page(self.lsmagic())
            return
        info = self.inspect(name, detail_level=detail_level)
        if not info.text and not info.signatures and '.' not in name and not name.startswith('%'):
            info = inspect_magic(self, name, detail_level) or info
        if not info.text and not info.signatures:
            page(f'Object `{name}` not found.')
            return
        page(info.text)

    def ex(self, cmd: str):
        'Execute a Python statement in user_ns.'
        with self.builtin_trap(): exec(cmd, self.user_global_ns, self.user_ns)

    def ev(self, expr: str):
        'Evaluate a Python expression in user_ns.'
        with self.builtin_trap(): return eval(expr, self.user_global_ns, self.user_ns)

    def push(self, variables, interactive=True):
        'Inject variables (dict, space-separated names, or sequence of names from caller frame) into user_ns.'
        if isinstance(variables, dict): vdict = variables
        elif isinstance(variables, (str, list, tuple)):
            vlist = variables.split() if isinstance(variables, str) else list(variables)
            cf = sys._getframe(1)
            vdict = {}
            for name in vlist:
                try: vdict[name] = eval(name, cf.f_globals, cf.f_locals)
                except Exception: print(f'Could not get variable {name} from {cf.f_code.co_name}')
        else: raise ValueError('variables must be a dict/str/list/tuple')
        self.user_ns.update(vdict)
        if not interactive: self.user_ns_hidden.update(vdict)

    def user_expressions(self, expressions: dict):
        'Evaluate a dict of Python expressions in user_ns and return formatted or per-expression error dicts.'
        if not isinstance(expressions, dict): raise TypeError(f'user_expressions must be a dict, got {type(expressions).__name__}')
        out = {}
        for key, expr in expressions.items():
            try:
                with self.user_code():
                    val = eval(expr, self.user_global_ns, self.user_ns)
                    data, md = self.display_formatter.format(val)
                out[key] = dict(status='ok', data=data, metadata=md)
            except Exception:
                etype, evalue, _ = sys.exc_info()
                out[key] = dict(status='error', ename=etype.__name__, evalue=str(evalue),
                    traceback=traceback.format_exception_only(etype, evalue))
        return out

    def run_cell(self,
        raw_cell: str, # Raw Python or notebook-syntax cell source
        store_history: bool = False, # Record cell in history and advance execution_count?
        silent: bool = False, # Suppress displayhook, history storage, and post_run_cell?
        shell_futures: bool = True, # Share __future__ imports with the shell compiler?
        cell_id: str | None = None, # Optional notebook cell id
    ):
        "Run a non-suspending cell synchronously, as IPython's pseudo-sync runner does."
        with closing(self.run_cell_async(raw_cell, store_history, silent, shell_futures=shell_futures, cell_id=cell_id)) as coro:
            try: coro.send(None)
            except StopIteration as exc: return exc.value
        raise RuntimeError('Cell suspended. Use await shell.run_cell_async(code) for asynchronous execution.')

    def _store_result(self, result):
        ctx = self._ctx()
        if ctx is not None and ctx.session is not None: ctx.session.last_execution_result = result
        else: self._last_execution_result = result
        return result

    async def _exec_cell(self, raw_cell, transformed_cell, ec, silent, shell_futures, result):
        if shell_futures: compiler = self.compile
        else:
            compiler = type(self.compile)()
            compiler.get_code_name = self.compile.get_code_name
        cell_name = compiler.cache(transformed_cell, ec, raw_code=raw_cell)
        entered = False
        try:
            with self.user_code(): code_ast = compiler.ast_parse(transformed_cell, cell_name)
            with self.guard_ast(code_ast):
                entered = True
                code_ast = ast.fix_missing_locations(_AwaitMagics().visit(code_ast))
                await self.run_ast_nodes(code_ast.body, cell_name, 'none' if silent else self.ast_node_interactivity, compiler, result)
        except asyncio.CancelledError: raise
        except PermissionError as e:
            if entered: result.error_in_exec = e
            else: result.error_before_exec = e
            result.traceback = self._format_traceback((type(e), e, None), exception_only=True)
        except (SyntaxError, OverflowError, ValueError, TypeError, MemoryError, InputRejected) as e:
            result.error_before_exec = e
            result.traceback = self._format_traceback(exception_only=isinstance(e, (SyntaxError, InputRejected)))

    def _prepare_cell(self, raw_cell, transformed_cell, preprocessing_exc_tuple):
        if transformed_cell is not None: return transformed_cell, preprocessing_exc_tuple
        try: return self.transform_cell(raw_cell), preprocessing_exc_tuple
        except (Exception, KeyboardInterrupt): return raw_cell, sys.exc_info()

    def _resolve_count(self, outer, nested, execution_count):
        if execution_count is not None:
            if outer is not None and not nested:
                outer.execution_count = execution_count
                if outer.session is not None: outer.session.execution_count = execution_count
            return execution_count, True
        if outer is not None and not nested and outer.execution_count is not None: return outer.execution_count, True
        return self.execution_count, False

    def _advance_count(self, outer, nested, ec):
        if outer is not None and outer.session is not None:
            if not nested: outer.session.execution_count = ec + 1
        else: self._execution_count = ec + 1

    def _finish_cell(self, result, outer, nested, ec, store_history, silent, fixed_count):
        self._store_result(result)
        if store_history and not silent and not fixed_count: self._advance_count(outer, nested, ec)
        try:
            self.events.trigger('post_execute')
            if not silent: self.events.trigger('post_run_cell', result)
        except BaseException as e:
            if result.success: result.error_in_exec = e
            raise

    async def run_cell_async(self,
        raw_cell: str, # Raw Python or notebook-syntax cell source
        store_history: bool = False, # Record cell in In/Out history and advance standalone execution_count?
        silent: bool = False, # Suppress output, history storage, and post_run_cell?
        shell_futures: bool = True, # Share __future__ imports with the shell compiler?
        *,
        transformed_cell: str | None = None, # Pre-transformed Python source (transformed automatically if None)
        preprocessing_exc_tuple=None, # Optional exc_info tuple from an external transform_cell call
        cell_id: str | None = None, # Optional notebook cell id
        cell_meta: dict | None = None, # Optional notebook cell metadata
        execution_count: int | None = None, # Optional caller-supplied wire execution count
    ):
        'Transform and execute raw_cell asynchronously, firing pre/post events inside the execution context.'
        if not raw_cell or raw_cell.isspace():
            info = ExecutionInfo(raw_cell, store_history, silent, shell_futures, cell_id, cell_meta,
                raw_cell if transformed_cell is None else transformed_cell)
            return self._store_result(ExecutionResult(info))

        transformed_cell, preprocessing_exc_tuple = self._prepare_cell(raw_cell, transformed_cell, preprocessing_exc_tuple)
        info = ExecutionInfo(raw_cell, store_history, silent, shell_futures, cell_id, cell_meta, transformed_cell)
        result = ExecutionResult(info)
        outer = self._ctx()
        nested = outer is not None and outer.exec_result is not None
        ec, fixed_count = self._resolve_count(outer, nested, execution_count)
        result.execution_count = ec
        slot = self.history_manager.store_inputs(raw_cell, transformed_cell) if (store_history and not silent) else None

        with self._run_context(outer, ec, result, slot), self.builtin_trap():
            started = False
            try:
                self.events.trigger('pre_execute')
                if not silent: self.events.trigger('pre_run_cell', info)
                if preprocessing_exc_tuple is not None:
                    result.error_before_exec = preprocessing_exc_tuple[1]
                    result.traceback = self._format_traceback(preprocessing_exc_tuple)
                else:
                    started = True
                    await self._exec_cell(raw_cell, transformed_cell, ec, silent, shell_futures, result)
                if result.traceback and (nested or self.emit_cell_errors):
                    err = result.error
                    self._showtraceback(type(err), err, result.traceback)
            except BaseException as e:
                if result.success:
                    if started: result.error_in_exec = e
                    else: result.error_before_exec = e
                raise
            finally: self._finish_cell(result, outer, nested, ec, store_history, silent, fixed_count)
        return result

    async def run_ast_nodes(self, nodelist, cell_name, interactivity, compiler, result):
        if not nodelist: return
        nodelist, eval_idxs = _prepare_ast_nodes(nodelist, interactivity)
        lines, toks = _tokens_for_semicolon(result.info.transformed_cell or '') if eval_idxs else ([], [])
        for idx, node in enumerate(nodelist):
            is_eval = idx in eval_idxs and not _followed_by_semicolon(node, lines, toks)
            mod, mode = (ast.Expression(node.value), 'eval') if is_eval else (ast.Module([node], []), 'exec')
            with self.user_code(): code = compiler(mod, cell_name, mode)
            if await self.run_code(code, result, is_eval=is_eval): return

    async def run_awaitable(self,
        val, # Value or awaitable returned by user code
    ):
        'Await `val` if awaitable, running each synchronous step inside `self.user_code()`.'
        __tracebackhide__ = True
        if not inspect.isawaitable(val): return val
        return await _StepInUserCode(val, self.user_code)

    async def run_code(self, code_obj, result, *, is_eval=False):
        try:
            if code_obj.co_flags & inspect.CO_COROUTINE: val = await self.run_awaitable(eval(code_obj, self.user_global_ns, self.user_ns))
            else:
                with self.user_code(): val = eval(code_obj, self.user_global_ns, self.user_ns)
            if is_eval: self._handle_result(val, result)
        except asyncio.CancelledError: raise
        except BaseException as e:
            result.error_in_exec = e
            result.traceback = self._format_traceback(tb_offset=1)
            return True
        return False

    def _format_traceback(self, exc_tuple=None, *, tb_offset=None, exception_only=False) -> list[str]:
        etype, evalue, tb = sys.exc_info() if exc_tuple is None else exc_tuple
        if etype is None: return []
        if tb_offset and tb is not None:
            for _ in range(tb_offset):
                if tb.tb_next is None: break
                tb = tb.tb_next
        while tb is not None and tb.tb_frame.f_locals.get('__tracebackhide__') and tb.tb_next is not None: tb = tb.tb_next
        if issubclass(etype, UsageError): return [f'{etype.__name__}: {evalue}\n']
        if exception_only or tb is None: return traceback.format_exception_only(etype, evalue)
        return traceback.format_exception(etype, evalue, tb)

    def _showtraceback(self, etype, evalue, stb): sys.stderr.write(''.join(stb))

    def showtraceback(self, exc_tuple=None, filename=None, tb_offset=None, exception_only=False,
        running_compiled_code=False, **kwargs):
        exc = sys.exc_info() if exc_tuple is None else exc_tuple
        lines = self._format_traceback(exc, tb_offset=tb_offset, exception_only=exception_only)
        if lines: self._showtraceback(exc[0], exc[1], lines)
