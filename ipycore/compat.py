'IPython compatibility mixins backed directly by Shell and RunResult.'
# Copyright (C) 2001 Janko Hauser; 2001-2007 Fernando Perez;
# 2008-2011 The IPython Development Team. BSD-3-Clause.

import inspect, os, sys, types
from dataclasses import dataclass
from io import StringIO

from fastcore.aio import maybe_await, then

from .display import semicolon_at_end_of_expression
from .error import TryNext, UsageError
from .magic import MAGIC_NO_VAR_EXPAND_ATTR, MAGIC_OUTPUT_CAN_BE_SILENCED
from .magics import _run_command
from .text import DollarFormatter, SList

__all__ = ['ExecutionInfo', 'IPythonCompat', 'ResultCompat']


@dataclass(frozen=True)
class ExecutionInfo:
    raw_cell: str
    store_history: bool
    silent: bool
    shell_futures: bool
    cell_id: str | None
    cell_meta: dict | None = None
    transformed_cell: str | None = None


class ResultCompat:
    'Legacy IPython ExecutionResult attributes backed directly by RunResult.'
    @property
    def result(self): return self.value

    @property
    def success(self): return self.ok

    @property
    def execution_count(self): return self.count

    @property
    def error_before_exec(self): return self.error if self.before_exec else None

    @property
    def error_in_exec(self): return None if self.before_exec else self.error

    def raise_error(self):
        if self.error is not None: raise self.error


class _HookChain(list):
    def __call__(self, *args, **kwargs):
        for _, func in self:
            try: return func(*args, **kwargs)
            except TryNext: continue
        raise TryNext


class IPythonCompat:
    'Legacy IPython InteractiveShell attributes and methods backed directly by Shell.'
    async_posts_events = True

    @property
    def user_ns(self): return self.ns

    @property
    def user_global_ns(self): return self.ns

    @property
    def ast_node_interactivity(self): return self.interactivity

    @ast_node_interactivity.setter
    def ast_node_interactivity(self, val): self.interactivity = val

    @property
    def input_transformers_cleanup(self): return self.input_transformer_manager.cleanup_transforms

    @property
    def execution_count(self):
        if (ctx := self._ctx()) is not None and ctx.count is not None: return ctx.count
        return self._session().execution_count

    @execution_count.setter
    def execution_count(self, val):
        if (ctx := self._ctx()) is not None and ctx.count is not None: ctx.count = val
        else: self._session().execution_count = val

    @property
    def last_execution_result(self): return self._session().last_result

    @property
    def last_execution_succeeded(self):
        r = self.last_execution_result
        return True if r is None else r.ok

    def get_ipython(self): return self

    def set_hook(self, name, hook, priority=50, str_key=None, re_key=None):
        chain = self.hooks.setdefault(name, _HookChain())
        chain.append((priority, types.MethodType(hook, self)))
        chain.sort(key=lambda pair: pair[0])

    def enable_gui(self, gui=None): self.active_eventloop = gui

    def set_next_input(self, text: str, replace: bool = False):
        self.payload_manager.write_payload(dict(source='set_next_input', text=text, replace=bool(replace)), single=True)

    def transform_cell(self, raw_cell):
        with self.user_code(): return self.input_transformer_manager.transform_cell(raw_cell)

    def ex(self, cmd: str):
        'Execute a Python statement in `ns`.'
        with self.builtin_trap(): exec(cmd, self.ns, self.ns)

    def ev(self, expr: str):
        'Evaluate a Python expression in `ns`.'
        with self.builtin_trap(): return eval(expr, self.ns, self.ns)

    def push(self, variables, interactive=True):
        'Inject variables (dict, space-separated names, or sequence of names from caller frame) into `ns`.'
        if isinstance(variables, dict): vdict = variables
        elif isinstance(variables, (str, list, tuple)):
            vlist = variables.split() if isinstance(variables, str) else list(variables)
            cf = sys._getframe(1)
            vdict = {}
            for name in vlist:
                try: vdict[name] = eval(name, cf.f_globals, cf.f_locals)
                except Exception: print(f'Could not get variable {name} from {cf.f_code.co_name}')
        else: raise ValueError('variables must be a dict/str/list/tuple')
        self.ns.update(vdict)
        if not interactive: self.user_ns_hidden.update(vdict)

    def var_expand(self, cmd, depth=0, formatter=DollarFormatter()):
        ns = self.ns.copy()
        try: ns.update(sys._getframe(depth+1).f_locals)
        except ValueError: pass
        try: return formatter.vformat(cmd, [], ns)
        except Exception: return cmd

    def register_magics(self, *magic_objects):
        'Register one or more @magics_class classes or Magics instances.'
        for m in magic_objects:
            if not getattr(m, 'registered', False):
                raise ValueError(f'Class of magics {m!r} was constructed without the @magics_class decorator')
            if isinstance(m, type): m = m(shell=self)
            for mtype in self.magics: self.magics[mtype].update(m.magics[mtype])

    def register_magic_function(self, func, magic_kind='line', magic_name=None):
        'Register f(line), f(line, cell), or f(line, cell=None) as a magic.'
        self.register_magic(func, magic_kind, magic_name)

    def find_line_magic(self, magic_name): return self.magics['line'].get(magic_name)
    def find_cell_magic(self, magic_name): return self.magics['cell'].get(magic_name)

    def find_magic(self, magic_name, magic_kind='line'):
        if magic_kind in ('line', 'cell'): return self.magics[magic_kind].get(magic_name)
        raise ValueError(f'Unknown magic kind: {magic_kind}')

    def _invoke_magic(self, fn, line, cell, stack_depth):
        with self.builtin_trap(), self.user_code():
            if not getattr(fn, MAGIC_NO_VAR_EXPAND_ATTR, False): line = self.var_expand(line, stack_depth)
            args = (line,) if cell is None else (line, cell)
            kw = dict(local_ns=sys._getframe(stack_depth).f_locals if cell is None else self.ns) if getattr(fn, 'needs_local_scope', False) else {}
            res = fn(*args, **kw)
        if inspect.isawaitable(res): res = self.run_awaitable(res)
        if getattr(fn, MAGIC_OUTPUT_CAN_BE_SILENCED, False) and semicolon_at_end_of_expression(line if cell is None else cell):
            return then(res, lambda _: None)
        return res

    def run_line_magic(self, magic_name, line, _stack_depth=1):
        fn = self.magics['line'].get(magic_name)
        if fn is None:
            if magic_name.startswith('%'):
                raise UsageError(f'Line magic function `%{magic_name}` not found. A cell magic (%%) must start the cell; remove or move the lines above it.')
            extra = f' (But cell magic `%%{magic_name}` exists, did you mean that instead?)' if self.find_cell_magic(magic_name) else ''
            raise UsageError(f'Line magic function `%{magic_name}` not found{extra}.')
        return self._invoke_magic(fn, line, None, _stack_depth + 1)

    async def run_line_magic_async(self, magic_name, line, _stack_depth=1):
        __tracebackhide__ = True
        return await maybe_await(self.run_line_magic(magic_name, line, _stack_depth + 1))

    def run_cell_magic(self, magic_name, line, cell, _stack_depth=1):
        fn = self.magics['cell'].get(magic_name)
        if fn is None:
            extra = f' (But line magic `%{magic_name}` exists, did you mean that instead?)' if self.find_line_magic(magic_name) else ''
            raise UsageError(f'Cell magic `%%{magic_name}` not found{extra}.')
        if not cell: raise UsageError(f'%%{magic_name} is a cell magic, but the cell body is empty.')
        return self._invoke_magic(fn, line, cell, _stack_depth + 1)

    async def run_cell_magic_async(self, magic_name, line, cell, _stack_depth=1):
        __tracebackhide__ = True
        return await maybe_await(self.run_cell_magic(magic_name, line, cell, _stack_depth + 1))

    def _foreground(self, cmd):
        with self.builtin_trap(), self.user_code(): cmd = self.var_expand(cmd, 2)
        if cmd.rstrip().endswith('&'): raise OSError('Background processes not supported.')
        if os.name == 'nt': return os.environ.get('COMSPEC', 'cmd.exe'), '/c', cmd
        return os.environ.get('SHELL') or '/bin/sh', '-c', cmd

    async def system(self, cmd):
        self.ns['_exit_code'] = await _run_command(self, self._foreground(cmd), sys.stdout)

    async def getoutput(self, cmd):
        out = StringIO()
        await _run_command(self, self._foreground(cmd), out)
        return SList(out.getvalue().splitlines())

    def show_usage(self): print(self._builtins.lsmagic())

    def run_cell(self,
        raw_cell: str, # Raw Python or notebook-syntax cell source
        store_history: bool = False, # Record cell in history and advance execution_count?
        silent: bool = False, # Suppress displayhook, history storage, and post_run_cell?
        shell_futures: bool = True, # Share __future__ imports with the shell compiler?
        cell_id: str | None = None, # Optional notebook cell id
    ):
        "Run a non-suspending cell synchronously, as IPython's pseudo-sync runner does."
        return self.run(raw_cell, store_history=store_history, silent=silent, shell_futures=shell_futures, cell_id=cell_id)

    async def run_cell_async(self,
        raw_cell: str, # Raw Python or notebook-syntax cell source
        store_history: bool = False, # Record cell in history and advance standalone execution_count?
        silent: bool = False, # Suppress output, history storage, and post_run_cell?
        shell_futures: bool = True, # Share __future__ imports with the shell compiler?
        *,
        cell_id: str | None = None, # Optional notebook cell id
        cell_meta: dict | None = None, # Optional notebook cell metadata
    ):
        'Transform and execute `raw_cell` asynchronously, firing pre/post events inside the execution context.'
        return await self.arun(raw_cell, store_history=store_history, silent=silent,
            shell_futures=shell_futures, cell_id=cell_id, cell_meta=cell_meta)

    def showtraceback(self, exc_tuple=None, filename=None, tb_offset=None, exception_only=False,
        running_compiled_code=False, **kwargs):
        exc = sys.exc_info() if exc_tuple is None else exc_tuple
        lines = self.format_error(exc, tb_offset=tb_offset, exception_only=exception_only)['traceback']
        if lines: self._showtraceback(exc[0], exc[1], lines)
