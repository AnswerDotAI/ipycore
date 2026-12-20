'Core in-process Python Shell, Session, RunResult, and ContextVar execution engine.'
# Copyright (C) 2001 Janko Hauser; 2001-2007 Fernando Perez;
# 2008-2011 The IPython Development Team. BSD-3-Clause.

import ast, asyncio, builtins, contextvars, inspect, sys, threading, tokenize, traceback
from contextlib import closing, contextmanager, nullcontext, suppress
from dataclasses import dataclass, field
from io import StringIO
from types import ModuleType

from fastcore.basics import store_attr

from .compat import ExecutionInfo, IPythonCompat, ResultCompat, _Hooks
from .compilerop import CachingCompiler
from .completion import complete_shell, inspect_magic, inspect_shell
from .display import _DisplayPubFacade, display
from .error import InputRejected, UsageError
from .events import EventManager
from .extensions import ExtensionManager
from .formatters import DisplayFormatter
from .history import HistoryManager
from .install import install as install_shims
from .io import IOSink, active_display_sink, use_sink
from .magic import MagicsManager
from .magics import BuiltinMagics
from .page import as_hook, display_page, page
from .payload import PayloadManager
from .transform import TransformerManager

__all__ = ['RunResult', 'Session', 'Shell', 'active_shell']


class RunResult(ResultCompat):
    'Outcome of executing one cell on a `Shell`.'
    def __init__(self,
        info: ExecutionInfo | None = None, # Cell execution metadata
        count: int | None = None, # Execution count for this cell
        *,
        value=None, # Final evaluated expression value, if any
        error: BaseException | None = None, # Raised exception before or during execution
        evalue: str | None = None, # Rendered string form of `error`
        traceback: list[str] | None = None, # Formatted traceback lines on error
        before_exec: bool = False, # True when error occurred during transform, parse, or guard entry
    ): store_attr()

    @property
    def ok(self) -> bool: return self.error is None

    def __repr__(self):
        err = f', error={self.error!r}' if self.error is not None else ''
        return f'RunResult(count={self.count!r}, value={self.value!r}{err})'


@dataclass
class _ExecCtx:
    'Per-request or per-cell execution state carried in a single ContextVar.'
    shell: 'Shell'
    session: 'Session'
    count: int | None = None
    fixed_count: bool = False
    exec_result: RunResult | None = None
    history_slot: int | None = None
    payloads: list = field(default_factory=list)
    inline_draw_called: bool = False
    _active: bool = True


_exec_ctx = contextvars.ContextVar('ipycore.exec_ctx', default=None)
_installed_shell = None
_MISSING = object()
_builtin_lock = threading.Lock()
_builtin_depth = 0
_builtin_saved = _MISSING
_builtins_installed = False


def active_shell():
    'Return the active `Shell` for the current execution context, or the installed singleton.'
    if (ctx := _exec_ctx.get()) is not None: return ctx.shell
    return _installed_shell


@contextmanager
def _activate_ctx(ctx: _ExecCtx):
    tok = _exec_ctx.set(ctx)
    try: yield ctx
    finally:
        ctx._active = False
        _exec_ctx.reset(tok)


class Session:
    'Per-client execution state sharing a `Shell`.'
    def __init__(self, shell: 'Shell'):
        self.shell = shell
        self.execution_count = 1
        self.last_result = None

    @contextmanager
    def bind(self,
        sink: IOSink | None = None, # Optional IO sink bound for the request
        *,
        count: int | None = None, # Optional fixed wire execution count for the request
    ):
        'Bind this session (and optional IO sink and fixed wire count) for one request.'
        if count is not None: self.execution_count = count
        ctx = _ExecCtx(shell=self.shell, session=self, count=count, fixed_count=count is not None)
        with _activate_ctx(ctx), (use_sink(sink) if sink is not None else nullcontext()): yield ctx

    def close(self):
        'Close open Matplotlib figures owned by this session.'
        if (inline := sys.modules.get('ipycore.inline')) is not None: inline.close_session_figures(self)


def _safe_str(exc) -> str:
    try: return str(exc)
    except KeyboardInterrupt as ki:
        ki.__context__ = None
        raise
    except Exception: return '<exception str() failed>'


def _is_plain_exc(etype, evalue, check_chain) -> bool:
    if evalue is None or issubclass(etype, (SyntaxError, BaseExceptionGroup, ImportError, NameError, AttributeError)): return False
    if check_chain and (evalue.__cause__ is not None or (evalue.__context__ is not None and not evalue.__suppress_context__)): return False
    try: return getattr(evalue, '__notes__', None) is None
    except Exception: return False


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


_ASYNC_CALLS = dict(run_line_magic='run_line_magic_async', run_cell_magic='run_cell_magic_async')


class _AwaitMagics(ast.NodeTransformer):
    'Rewrite top-level and async-def get_ipython() magic calls to await their async forms.'
    def __init__(self): self.in_async = True

    def _visit_scope(self, node, in_async):
        prev = self.in_async
        for name, val in ast.iter_fields(node):
            self.in_async = in_async if name == 'body' else prev
            if isinstance(val, list): setattr(node, name, [self.visit(x) if isinstance(x, ast.AST) else x for x in val])
            elif isinstance(val, ast.AST): setattr(node, name, self.visit(val))
        self.in_async = prev
        return node

    def visit_FunctionDef(self, node): return self._visit_scope(node, False)
    def visit_ClassDef(self, node): return self._visit_scope(node, False)
    def visit_Lambda(self, node): return self._visit_scope(node, False)
    def visit_AsyncFunctionDef(self, node): return self._visit_scope(node, True)

    def visit_Await(self, node):
        if _is_ipy_call(node.value, _ASYNC_CALLS): return node
        return self.generic_visit(node)

    def visit_Call(self, node):
        if self.in_async and _is_ipy_call(node, _ASYNC_CALLS):
            node = self.generic_visit(node)
            node.func.attr = _ASYNC_CALLS[node.func.attr]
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


class Shell(IPythonCompat):
    'In-process Python execution shell with composable sessions, sinks, formatting, and IPython compatibility.'
    async_magics = True

    @classmethod
    def initialized(cls): return active_shell() is not None

    @classmethod
    def instance(cls, *args, **kwargs):
        global _installed_shell
        if (sh := active_shell()) is not None: return sh
        _installed_shell = cls(*args, **kwargs)
        return _installed_shell

    @classmethod
    def clear_instance(cls):
        global _installed_shell
        _installed_shell = None

    def __init__(self, *,
        ns: dict | None = None, # Optional existing namespace dict
        module: ModuleType | None = None, # Optional module backing `ns`
        cache_size: int = 1000, # Maximum cached Out/_N outputs (0 disables output caching)
        interactivity: str = 'last_expr', # 'last_expr' | 'all' | 'last_expr_or_assign' | 'last' | 'none'
        emit_errors: bool = True, # Write cell tracebacks to stderr on error?
        inline_mpl: bool = True, # Auto-enable inline Matplotlib when an inline backend is active?
        figure_format: str = 'retina', # Default inline Matplotlib format ('retina' | 'png' | 'svg')
        user_code=None, # Optional () -> context manager wrapping synchronous user code
        code_name=None, # Optional (raw, transformed, count) -> filename callback
        guard_ast=None, # Optional (shell, code_ast) -> context manager guarding parsed AST execution
        wrap_command=None, # Optional (proc) -> sync context manager wrapping shell commands
    ):
        self.user_module = module if module is not None else ModuleType('__main__')
        if ns is None: self.ns = self.user_module.__dict__
        else:
            self.ns = ns
            self.ns.setdefault('__name__', self.user_module.__name__)
        self.ns.update(__builtin__=builtins, __builtins__=builtins, get_ipython=active_shell, display=display)
        self.user_ns_hidden = self.ns.copy()

        self.interactivity = interactivity
        self.emit_errors = emit_errors
        self._inline_auto = bool(inline_mpl)
        self._inline_enabled = False
        self._set_figure_format(figure_format)
        self._user_code = nullcontext if user_code is None else user_code
        self._guard_ast = guard_ast
        self._wrap_command = (lambda proc: nullcontext()) if wrap_command is None else wrap_command

        self.default_session = Session(self)
        self._completer = None
        self._main_mod_cache = {}
        self.active_eventloop = None
        self.history_manager = HistoryManager(self, cache_size=cache_size)
        self.history_manager.bind_user_ns(self.ns, self.user_ns_hidden)
        self.payload_manager = PayloadManager(self)
        self.hooks = _Hooks()
        self.set_hook('show_in_pager', as_hook(display_page), 99)

        self.compile = CachingCompiler(code_name=code_name)
        self.input_transformer_manager = TransformerManager()
        self.events = EventManager(self)
        self.display_formatter = DisplayFormatter()
        self.display_pub = _DisplayPubFacade()
        self.extension_manager = ExtensionManager(self)
        self.magics_manager = MagicsManager(self)
        self.magics = self.magics_manager.magics
        self._builtins = BuiltinMagics(self)

    def install(self):
        'Claim single-process application ownership: register IPython shims, singleton instance, __main__, and builtins.'
        global _installed_shell, _builtins_installed, _builtin_saved
        install_shims()
        _installed_shell = self
        if self.user_module.__dict__ is self.ns: sys.modules[self.user_module.__name__] = self.user_module
        with _builtin_lock:
            builtins.get_ipython = active_shell
            builtins.display = display
            _builtin_saved = active_shell
            _builtins_installed = True
        return self

    def uninstall(self):
        'Release singleton ownership without touching inline Matplotlib hooks.'
        global _installed_shell
        if _installed_shell is self: _installed_shell = None

    def close(self):
        'Release singleton ownership, close owned Matplotlib figures, and clear inline displayhook when idle.'
        self.uninstall()
        if (inline := sys.modules.get('ipycore.inline')) is not None: inline.close_shell_figures(self)
        if self._inline_enabled and _installed_shell is None and (plt := sys.modules.get('matplotlib.pyplot')) is not None:
            self._inline_enabled = False
            with self.builtin_trap(), suppress(ValueError): plt.uninstall_repl_displayhook()

    def __enter__(self): return self
    def __exit__(self, *args): self.close()

    def _ctx(self):
        ctx = _exec_ctx.get()
        return ctx if ctx is not None and ctx.shell is self else None

    def _session(self) -> Session:
        ctx = self._ctx()
        return ctx.session if ctx is not None else self.default_session

    def new_session(self) -> Session: return Session(self)

    def user_code(self): return self._user_code()

    def user_vars(self, types=None) -> dict:
        'Return user variables in `ns`, excluding `_`-prefixed names and unchanged hidden bindings.'
        missing = object()
        type_names = set(types.split() if isinstance(types, str) else types) if types else None
        return {name: val for name, val in self.ns.copy().items()
            if not name.startswith('_') and self.user_ns_hidden.get(name, missing) is not val
            and (type_names is None or type(val).__name__ in type_names)}

    def format(self, obj, include=None, exclude=None):
        'Format `obj` into a `(mime_bundle, metadata)` pair.'
        return self.display_formatter.format(obj, include=include, exclude=exclude)

    def register_formatter(self, mime: str, typ, fn=None):
        'Register (or clear when `fn` is None) a formatter for `mime` keyed by type, `(module, name)`, or `module.QualName`.'
        self.display_formatter.register(mime, typ, fn)

    def register_metadata(self, typ, md_or_fn=None):
        'Register (or clear when None) per-type metadata dict or `(obj, data, meta) -> meta` hook.'
        self.display_formatter.register_metadata(typ, md_or_fn)

    def register_magic(self,
        fn, # Callable implementing the magic
        kind: str = 'line', # 'line', 'cell', or 'line_cell'
        name: str | None = None, # Magic name without '%' prefix (defaults to `fn.__name__`)
    ):
        'Register a callable as a line, cell, or line_cell magic on this shell.'
        self.magics_manager.register_function(fn, kind, name)
        return fn

    def _set_figure_format(self, fmt):
        if fmt not in ('png', 'svg', 'retina'): raise ValueError(f"Expected png, svg, or retina; got {fmt!r}")
        self._figure_format = fmt
        if self._inline_enabled:
            from .inline import select_figure_format
            select_figure_format(self, fmt)

    def enable_inline(self, fmt: str | None = None):
        'Enable inline Matplotlib figure display for this shell.'
        from .inline import configure_inline_support
        configure_inline_support(self, fmt)

    def publish_result(self,
        data: dict, # MIME-keyed result bundle
        metadata: dict | None = None, # Optional MIME-keyed metadata
        count: int | None = None, # Execution count for the result (defaults to active execution_count)
    ):
        'Publish a preformatted execute_result bundle to the active IOSink without modifying history.'
        if not data: return
        ec = self.execution_count if count is None else count
        active_display_sink().result(data, metadata or {}, ec)

    def _handle_result(self, val, result):
        if val is None: return
        with self.user_code(): data, md = self.display_formatter.format(val)
        result.value = val
        ctx = self._ctx()
        slot = ctx.history_slot if ctx is not None else None
        self.history_manager.store_output(slot, val, data.get('text/plain') if data else None)
        if data: self.publish_result(data, md, result.count)

    def _cell_ctx(self, outer, sess, ec, fixed, result):
        payloads = outer.payloads if outer is not None else []
        return _activate_ctx(_ExecCtx(shell=self, session=sess, count=ec, fixed_count=fixed, exec_result=result, payloads=payloads))

    @contextmanager
    def builtin_trap(self):
        'Ensure `get_ipython()` resolves to this shell safely across concurrent threads.'
        global _builtin_depth, _builtin_saved
        ctx_cm = _activate_ctx(_ExecCtx(shell=self, session=self.default_session)) if self._ctx() is None else nullcontext()
        tracked = not _builtins_installed
        with ctx_cm:
            if tracked:
                with _builtin_lock:
                    if _builtin_depth == 0:
                        _builtin_saved = getattr(builtins, 'get_ipython', _MISSING)
                        if _builtin_saved is not active_shell: builtins.get_ipython = active_shell
                    _builtin_depth += 1
            try: yield
            finally:
                if tracked:
                    with _builtin_lock:
                        _builtin_depth -= 1
                        if _builtin_depth == 0 and _builtin_saved is not active_shell:
                            if _builtin_saved is _MISSING:
                                if getattr(builtins, 'get_ipython', _MISSING) is active_shell: del builtins.get_ipython
                            else: builtins.get_ipython = _builtin_saved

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

    def history(self,
        access_type: str = 'tail', # Query mode: 'tail', 'range', or 'search'
        *,
        output: bool = False, # Include output repr strings?
        raw: bool = True, # Return raw input rather than transformed Python?
        session: int = 0, # Session number for 'range' queries (0 = current)
        start: int = 1, # Starting 1-based slot for 'range' queries
        stop: int | None = None, # Exclusive stop slot for 'range' queries
        n: int | None = None, # Maximum entries to return
        pattern: str | None = None, # Glob pattern for 'search' queries
        unique: bool = False, # Deduplicate matches in 'search' queries?
        include_latest: bool = False, # Include the most recent entry in 'tail' queries?
    ) -> list:
        'Query shell input/output history by tail, range, or glob search.'
        if access_type == 'tail': return self.history_manager.get_tail(n, raw=raw, output=output, include_latest=include_latest)
        if access_type == 'range': return self.history_manager.get_range(session=session, start=start, stop=stop, raw=raw, output=output)
        if access_type == 'search': return self.history_manager.search(pattern=pattern, raw=raw, output=output, n=n, unique=unique)
        raise ValueError(f'Unknown history access_type: {access_type!r}')

    def _pinfo(self, line, detail_level=0):
        name = line.strip()
        if not name:
            page(self._builtins.lsmagic())
            return
        info = self.inspect(name, detail_level=detail_level)
        if not info.text and not info.signatures and '.' not in name and not name.startswith('%'):
            info = inspect_magic(self, name, detail_level) or info
        if not info.text and not info.signatures:
            page(f'Object `{name}` not found.')
            return
        page(info.text)

    def user_expressions(self, expressions: dict):
        'Evaluate a dict of Python expressions in `ns` and return formatted or per-expression error dicts.'
        if not isinstance(expressions, dict): raise TypeError(f'user_expressions must be a dict, got {type(expressions).__name__}')
        out = {}
        with self.builtin_trap():
            for key, expr in expressions.items():
                try:
                    with self.user_code():
                        val = eval(expr, self.ns, self.ns)
                        data, md = self.display_formatter.format(val)
                    out[key] = dict(status='ok', data=data, metadata=md)
                except Exception as e: out[key] = dict(status='error', **self.format_error(e, exception_only=True))
        return out

    def run(self,
        code: str, # Raw Python or notebook-syntax cell source
        *,
        sink: IOSink | None = None, # Optional IO sink bound for this execution
        store_history: bool = False, # Record cell in history and advance execution_count?
        silent: bool = False, # Suppress displayhook, history storage, and post_run_cell?
        shell_futures: bool = True, # Share __future__ imports with the shell compiler?
        cell_id: str | None = None, # Optional notebook cell id
    ) -> RunResult:
        'Execute a non-suspending cell synchronously against the active session.'
        coro = self.arun(code, sink=sink, store_history=store_history, silent=silent, shell_futures=shell_futures, cell_id=cell_id)
        with closing(coro):
            try: coro.send(None)
            except StopIteration as exc: return exc.value
        raise RuntimeError('Cell suspended. Use await shell.arun(code) for asynchronous execution.')

    def _finish_cell(self, result, sess, silent):
        sess.last_result = result
        try:
            self.events.trigger('post_execute')
            if not silent: self.events.trigger('post_run_cell', result)
        except BaseException as e:
            if result.ok: result.error, result.before_exec = e, False
            raise

    async def _exec_cell(self, raw_cell, transformed_cell, ec, silent, shell_futures, result):
        compiler = self.compile if shell_futures else CachingCompiler(code_name=self.compile.get_code_name)
        cell_name = compiler.cache(transformed_cell, ec, raw_code=raw_cell)
        entered = False
        try:
            with self.user_code(): code_ast = compiler.ast_parse(transformed_cell, cell_name)
            guard = nullcontext() if self._guard_ast is None else self._guard_ast(self, code_ast)
            with guard:
                entered = True
                code_ast = ast.fix_missing_locations(_AwaitMagics().visit(code_ast))
                await self.run_ast_nodes(code_ast.body, cell_name, 'none' if silent else self.interactivity, compiler, result)
        except asyncio.CancelledError: raise
        except PermissionError as e: self._record_error(result, e, before_exec=not entered, exception_only=True)
        except (SyntaxError, OverflowError, ValueError, TypeError, MemoryError, InputRejected) as e:
            self._record_error(result, e, before_exec=True, exception_only=isinstance(e, (SyntaxError, InputRejected)))

    async def arun(self,
        code: str, # Raw Python or notebook-syntax cell source
        *,
        sink: IOSink | None = None, # Optional IO sink bound for this execution
        store_history: bool = False, # Record cell in history and advance execution_count?
        silent: bool = False, # Suppress output, history storage, and post_run_cell?
        shell_futures: bool = True, # Share __future__ imports with the shell compiler?
        cell_id: str | None = None, # Optional notebook cell id
        cell_meta: dict | None = None, # Optional notebook cell metadata
    ) -> RunResult:
        'Transform and execute `code` asynchronously against the active session.'
        sess = self._session()
        if not code or code.isspace():
            res = RunResult(ExecutionInfo(code, store_history, silent, shell_futures, cell_id, cell_meta, code))
            sess.last_result = res
            return res

        outer = self._ctx()
        nested = outer is not None and outer.exec_result is not None
        fixed = outer is not None and outer.fixed_count
        if store_history and not silent and not fixed:
            ec = sess.execution_count
            sess.execution_count = ec + 1
        else: ec = outer.count if (outer is not None and outer.count is not None) else sess.execution_count
        info = ExecutionInfo(code, store_history, silent, shell_futures, cell_id, cell_meta)
        result = RunResult(info, ec)
        sink_cm = use_sink(sink) if sink is not None else nullcontext()

        with sink_cm, self._cell_ctx(outer, sess, ec, fixed, result) as ctx, self.builtin_trap():
            started = False
            try:
                prep_err = None
                try: transformed = self.transform_cell(code)
                except (Exception, KeyboardInterrupt) as e: transformed, prep_err = code, e
                info.transformed_cell = transformed
                if store_history and not silent: ctx.history_slot = self.history_manager.store_inputs(code, transformed)
                self.events.trigger('pre_execute')
                if not silent: self.events.trigger('pre_run_cell', info)
                if prep_err is not None: self._record_error(result, prep_err, before_exec=True)
                else:
                    started = True
                    await self._exec_cell(code, transformed, ec, silent, shell_futures, result)
                if result.traceback and (nested or self.emit_errors):
                    self._showtraceback(type(result.error), result.error, result.traceback)
            except BaseException as e:
                if result.ok: result.error, result.before_exec = e, not started
                raise
            finally: self._finish_cell(result, sess, silent)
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
            if code_obj.co_flags & inspect.CO_COROUTINE: val = await self.run_awaitable(eval(code_obj, self.ns, self.ns))
            else:
                with self.user_code(): val = eval(code_obj, self.ns, self.ns)
            if is_eval: self._handle_result(val, result)
        except asyncio.CancelledError: raise
        except BaseException as e:
            self._record_error(result, e, before_exec=False, tb_offset=1)
            return True
        return False

    def _record_error(self, result, err, *, before_exec, tb_offset=None, exception_only=False):
        info = self.format_error(err, tb_offset=tb_offset, exception_only=exception_only)
        result.evalue, result.traceback = info['evalue'], info['traceback']
        result.error, result.before_exec = err, before_exec

    def format_error(self,
        exc: BaseException | tuple | None = None, # Exception instance, `(etype, evalue, tb)` tuple, or None for `sys.exc_info()`
        *,
        tb_offset: int | None = None, # Leading traceback frames to drop
        exception_only: bool = False, # Omit stack frames and format only the exception line?
        chain: bool = True, # Include chained `__cause__` / `__context__` exceptions?
    ) -> dict:
        'Render an exception inside `user_code()` into `{ename, evalue, traceback}`, propagating `KeyboardInterrupt` cleanly.'
        if exc is None: etype, evalue, tb = sys.exc_info()
        elif isinstance(exc, tuple): etype, evalue, tb = exc
        else: etype, evalue, tb = type(exc), exc, exc.__traceback__
        if etype is None: return dict(ename='', evalue='', traceback=[])
        if tb_offset and tb is not None:
            for _ in range(tb_offset):
                if tb.tb_next is None: break
                tb = tb.tb_next
        while tb is not None and tb.tb_frame.f_locals.get('__tracebackhide__') and tb.tb_next is not None: tb = tb.tb_next
        with self.user_code():
            ev = '' if evalue is None else _safe_str(evalue)
            has_tb = tb is not None and not exception_only
            if issubclass(etype, UsageError): lines = [f'{etype.__name__}: {ev}\n']
            elif _is_plain_exc(etype, evalue, chain and has_tb):
                mod = etype.__module__
                stype = etype.__qualname__ if mod in ('__main__', 'builtins') else f"{mod if isinstance(mod, str) else '<unknown>'}.{etype.__qualname__}"
                final = f'{stype}: {ev}\n' if ev else f'{stype}\n'
                lines = ['Traceback (most recent call last):\n', *traceback.format_tb(tb), final] if has_tb else [final]
            elif not has_tb: lines = traceback.format_exception_only(etype, evalue)
            else: lines = traceback.format_exception(etype, evalue, tb, chain=chain)
        return dict(ename=etype.__name__, evalue=ev, traceback=lines)

    def _showtraceback(self, etype, evalue, stb): sys.stderr.write(''.join(stb))
