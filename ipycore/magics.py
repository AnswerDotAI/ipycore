'Line and cell magics for in-process notebook execution.'
# Copyright (c) IPython Development Team.
# Distributed under the terms of the Modified BSD License.

import argparse, ast, gc, inspect, os, re, shlex, subprocess, sys, time, timeit
from functools import partial
from getopt import getopt, GetoptError
from pathlib import Path

from .display import HTML, Javascript, Latex, Markdown, SVG, capture_output, display, semicolon_at_end_of_expression
from .error import UsageError
from .magic import MAGIC_NO_VAR_EXPAND_ATTR, MAGIC_OUTPUT_CAN_BE_SILENCED, MagicsManager
from .script import arg_split, run_script, script_argv
from .text import DollarFormatter, SList
from .timing import TimeitResult, TimeitTemplateFiller, _format_time, clock, clock2

__all__ = ['MagicsMixin']


_time_args = argparse.ArgumentParser(add_help=False, exit_on_error=False)
_time_args.add_argument('--no-raise-error', action='store_true')


def _opts(args, short='', long=()):
    try: options, rest = getopt(args, short, long)
    except GetoptError as e: raise UsageError(str(e)) from e
    return dict(options), rest


def _foreground(cmd):
    if cmd.rstrip().endswith('&'): raise OSError('Background processes not supported.')
    shell = os.environ.get('SHELL') if os.name == 'posix' else None
    return subprocess.run(cmd, shell=True, executable=shell, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, errors='replace')


def _script(shell, line, cell):
    cmd = [shell, *shlex.split(line)]
    p = subprocess.run(cmd, input=cell, capture_output=True, text=True)
    sys.stdout.write(p.stdout)
    sys.stderr.write(p.stderr)
    p.check_returncode()


def _display_magic(cls, line, cell):
    if line: raise UsageError(f'%%{cls.__name__.lower()} does not take arguments')
    display(cls(cell))


class MagicsMixin:
    _figure_format = 'retina'
    _inline_enabled = False
    _inline_auto = True
    _inline_draw_called = False

    def init_magics(self):
        lines = ('pwd', 'cd', 'env', 'set_env', 'matplotlib', 'config', 'pinfo', 'pinfo2',
            'time', 'timeit', 'who_ls', 'who', 'whos', 'lsmagic', 'load_ext', 'unload_ext', 'reload_ext')
        self.magics_manager = MagicsManager(self)
        self.magics = self.magics_manager.magics
        line, cell = self.magics['line'], self.magics['cell']
        for name in lines: line[name] = getattr(self, name)
        self._main_mod_cache = {}
        line['run'] = self._run_script
        line['reset'] = self._soft_reset
        for name in ('capture', 'html', 'writefile', 'time', 'timeit'): cell[name] = getattr(self, name)
        for name in ('sh','bash'): cell[name] = partial(_script, name)
        for cls in (Javascript, Latex, Markdown, SVG): cell[cls.__name__.lower()] = partial(_display_magic, cls)
        cell['js'] = cell['javascript']

    def register_magics(self, *magic_objects):
        'Register one or more @magics_class classes or Magics instances.'
        self.magics_manager.register(*magic_objects)

    def register_magic_function(self, func, magic_kind='line', magic_name=None):
        'Register f(line), f(line, cell), or f(line, cell=None) as a magic.'
        self.magics_manager.register_function(func, magic_kind, magic_name)

    def find_line_magic(self, magic_name): return self.magics['line'].get(magic_name)
    def find_cell_magic(self, magic_name): return self.magics['cell'].get(magic_name)

    def find_magic(self, magic_name, magic_kind='line'):
        if magic_kind in ('line', 'cell'): return self.magics[magic_kind].get(magic_name)
        raise ValueError(f'Unknown magic kind: {magic_kind}')

    def var_expand(self, cmd, depth=0, formatter=DollarFormatter()):
        ns = self.user_ns.copy()
        try: ns.update(sys._getframe(depth+1).f_locals)
        except ValueError: pass
        try: return formatter.vformat(cmd, [], ns)
        except Exception: return cmd

    def run_line_magic(self, magic_name, line, _stack_depth=1):
        fn = self.magics['line'].get(magic_name)
        if fn is None:
            if magic_name.startswith('%'):
                raise UsageError(f'Line magic function `%{magic_name}` not found. A cell magic (%%) must start the cell; remove or move the lines above it.')
            extra = f' (But cell magic `%%{magic_name}` exists, did you mean that instead?)' if self.find_cell_magic(magic_name) else ''
            raise UsageError(f'Line magic function `%{magic_name}` not found{extra}.')
        with self.builtin_trap(), self.user_code():
            if not getattr(fn, MAGIC_NO_VAR_EXPAND_ATTR, False): line = self.var_expand(line, _stack_depth)
            res = fn(line, local_ns=sys._getframe(_stack_depth).f_locals) if getattr(fn, 'needs_local_scope', False) else fn(line)
        if getattr(fn, MAGIC_OUTPUT_CAN_BE_SILENCED, False) and not inspect.isawaitable(res):
            if semicolon_at_end_of_expression(line): return None
        return res

    async def run_line_magic_async(self, magic_name, line, _stack_depth=1):
        __tracebackhide__ = True
        res = self.run_line_magic(magic_name, line, _stack_depth + 1)
        if not inspect.isawaitable(res): return res
        res = await res
        fn = self.magics['line'].get(magic_name)
        if getattr(fn, MAGIC_OUTPUT_CAN_BE_SILENCED, False) and semicolon_at_end_of_expression(line): return None
        return res

    def run_cell_magic(self, magic_name, line, cell, _stack_depth=1):
        fn = self.magics['cell'].get(magic_name)
        if fn is None:
            extra = f' (But line magic `%{magic_name}` exists, did you mean that instead?)' if self.find_line_magic(magic_name) else ''
            raise UsageError(f'Cell magic `%%{magic_name}` not found{extra}.')
        if not cell: raise UsageError(f'%%{magic_name} is a cell magic, but the cell body is empty.')
        with self.builtin_trap(), self.user_code():
            if not getattr(fn, MAGIC_NO_VAR_EXPAND_ATTR, False): line = self.var_expand(line, _stack_depth)
            res = fn(line, cell, local_ns=self.user_ns) if getattr(fn, 'needs_local_scope', False) else fn(line, cell)
        if getattr(fn, MAGIC_OUTPUT_CAN_BE_SILENCED, False) and not inspect.isawaitable(res):
            if semicolon_at_end_of_expression(cell): return None
        return res

    async def run_cell_magic_async(self, magic_name, line, cell, _stack_depth=1):
        __tracebackhide__ = True
        res = self.run_cell_magic(magic_name, line, cell, _stack_depth + 1)
        if not inspect.isawaitable(res): return res
        res = await res
        fn = self.magics['cell'].get(magic_name)
        if getattr(fn, MAGIC_OUTPUT_CAN_BE_SILENCED, False) and semicolon_at_end_of_expression(cell): return None
        return res

    def load_ext(self, module_str):
        'Load an extension by module name.'
        module_str = module_str.strip()
        if not module_str: raise UsageError('Missing module name.')
        res = self.extension_manager.load_extension(module_str)
        if res == 'already loaded':
            print(f'The {module_str} extension is already loaded. To reload it, use:')
            print(f'  %reload_ext {module_str}')
        elif res == 'no load function': print(f'The {module_str} module is not an IPython extension.')

    def unload_ext(self, module_str):
        'Unload an extension by module name.'
        module_str = module_str.strip()
        if not module_str: raise UsageError('Missing module name.')
        res = self.extension_manager.unload_extension(module_str)
        if res == 'no unload function': print(f"The {module_str} extension doesn't define how to unload it.")
        elif res == 'not loaded': print(f'The {module_str} extension is not loaded.')

    def reload_ext(self, module_str):
        'Reload an extension by module name.'
        module_str = module_str.strip()
        if not module_str: raise UsageError('Missing module name.')
        self.extension_manager.reload_extension(module_str)

    def lsmagic(self, line=''):
        'List registered line and cell magics. Use -j or --json to return a dictionary.'
        opts, rest = _opts(shlex.split(line), 'j', ['json'])
        if rest: raise UsageError(f'Unrecognized arguments: {" ".join(rest)}')
        if opts:
            return {kind:{name:type(fn.__self__).__name__ if hasattr(fn, '__self__') else 'Other' for name,fn in funcs.items()}
                for kind,funcs in self.magics.items()}
        out = []
        for kind, prefix in (('line','%'), ('cell','%%')):
            out += [f'Available {kind} magics:', '  '.join(prefix+k for k in sorted(self.magics[kind])), '']
        return '\n'.join(out + ['Automagic is OFF, % prefix IS needed for line magics.'])

    def show_usage(self): print(self.lsmagic())

    def _run_script(self, line):
        'Run a Python script as __main__ and copy its variables to the shell; -i uses the live namespace.'
        tokens = script_argv(line)
        opts, files = _opts([arg for arg,_ in tokens], 'i')
        if not files: raise UsageError('%run requires a Python script filename.')
        if files[0].lower().endswith(('.ipy', '.ipynb')): raise UsageError('Running IPython scripts or notebooks requires full IPython.')
        run_script(self, tokens[-len(files):], '-i' in opts)

    def who_ls(self, line=''):
        'Return sorted user variables, optionally restricted to the given type names.'
        missing, types = object(), line.split()
        return sorted(name for name, val in self.user_ns.items() if not name.startswith('_')
            and self.user_ns_hidden.get(name, missing) is not val and (not types or type(val).__name__ in types))

    def _soft_reset(self, line):
        'Remove names listed by %who_ls. Only the forced soft form, %reset -sf, is supported.'
        opts, args = _opts(shlex.split(line), 'sf')
        if args or set(opts) != {'-s', '-f'}: raise UsageError('ipycore supports only a forced soft reset: %reset -sf.')
        for name in self.who_ls(): del self.user_ns[name]
        gc.collect()

    def _who_names(self, line):
        names = self.who_ls(line)
        if not names: print('No variables match your requested type.' if line else 'Interactive namespace is empty.')
        return names

    def who(self, line=''):
        'Print user variable names, optionally restricted by type.'
        if not (names := self._who_names(line)): return
        for i, name in enumerate(names, 1):
            print(name+'\t', end=' ')
            if i%9 == 0: print()
        print()

    def whos(self, line=''):
        'Show the types and values of user variables, summarizing arrays and long values.'
        if not (names := self._who_names(line)): return
        values = [self.user_ns[n] for n in names]
        types = [type(v).__name__ for v in values]
        nw = max(len('Variable'), *map(len, names)) + 3
        tw = max(len('Type'), *map(len, types)) + 3
        header = f"{'Variable':<{nw}}{'Type':<{tw}} Data/Info"
        print(header)
        print('-'*len(header))
        ndarray = getattr(sys.modules.get('numpy'), 'ndarray', None)
        for name, val, typ in zip(names, values, types):
            if typ in ('dict', 'list', 'tuple'): info = f'n={len(val)}'
            elif type(val) is ndarray:
                shape = 'x'.join(map(str, val.shape))
                size = val.nbytes
                info = f'{shape}: {val.size} elems, type `{val.dtype}`, {size} bytes'
                if size >= 1024**2: info += f' ({size/1024**2} Mb)'
                elif size >= 100000: info += f' ({size/1024} kb)'
            elif typ in ('DataFrame','Series'): info = f'Shape: {val.shape}'
            else:
                try: info = str(val)
                except Exception: info = f'<object with id {id(val)} (str() failed)>'
                info = info.replace('\n', r'\n')
                if len(info) >= 50: info = info[:25] + '<...>' + info[-25:]
            print(f'{name:<{nw}}{typ:<{tw}} {info}')

    def system(self, cmd):
        p = _foreground(self.var_expand(cmd, 1))
        sys.stdout.write(p.stdout)
        self.user_ns['_exit_code'] = p.returncode

    def getoutput(self, cmd): return SList(_foreground(self.var_expand(cmd, 1)).stdout.splitlines())

    def pwd(self, line): return os.getcwd()

    def cd(self, line):
        opts, path = _opts(shlex.split(line), 'q')
        try: os.chdir(os.path.expanduser(' '.join(path) or '~'))
        except OSError as e:
            print(e)
            return
        cwd = Path.cwd()
        self.history_manager.dir_hist.append(cwd)
        if '-q' not in opts: print(cwd)

    def env(self, line):
        'Get or set a variable, or list the environment with likely secrets hidden.'
        line = line.strip()
        if not line: return {k:'<hidden>' if any(s in k.lower() for s in ('key','token','secret')) else v for k,v in os.environ.items()}
        if '=' in line or ' ' in line: return self.set_env(line)
        if line not in os.environ: raise UsageError(f'Environment does not have key: {line}')
        return os.environ[line]

    def set_env(self, line):
        var, sep, value = line.partition('=' if '=' in line else ' ')
        var,value = var.strip(),value.strip()
        if not var or not sep or re.search(r'\s', var): raise UsageError("usage is 'set_env var=val'")
        os.environ[var] = value
        print(f'env: {var}={value}')

    def writefile(self, line, cell):
        opts,args = _opts(shlex.split(line, posix=False), 'a', ['append'])
        if len(args) != 1: raise UsageError('%%writefile [-a] filename')
        name = args[0]
        if name[0] in ('"', "'") and name[-1] == name[0]: name = name[1:-1]
        path = Path(name).expanduser()
        mode = 'a' if opts else 'w'
        action = 'Writing' if not path.exists() else 'Appending to' if opts else 'Overwriting'
        print(f'{action} {path}')
        with path.open(mode, encoding='utf-8') as f: f.write(cell)

    def html(self, line, cell):
        opts,args = _opts(shlex.split(line), long=['isolated'])
        if args: raise UsageError('%%html [--isolated]')
        display(HTML(cell), metadata={'text/html':{'isolated':True}} if '--isolated' in opts else None)


    async def capture(self, line, cell):
        opts,args = _opts(shlex.split(line), long=['no-stdout','no-stderr','no-display'])
        if len(args) > 1: raise UsageError('%%capture [name]')
        cap_args = ('--no-stdout' not in opts, '--no-stderr' not in opts, '--no-display' not in opts)
        with capture_output(*cap_args) as io: res = await self.run_cell_async(cell)
        err = res.error_in_exec or res.error_before_exec
        if isinstance(err, KeyboardInterrupt): raise err
        if args:
            if semicolon_at_end_of_expression(cell): self.user_ns.pop(args[0], None)
            else: self.user_ns[args[0]] = io

    def _set_figure_format(self, fmt):
        if fmt not in ('png', 'svg', 'retina'): raise ValueError(f"Expected png, svg, or retina; got {fmt!r}")
        self._figure_format = fmt
        if self._inline_enabled:
            from .inline import select_figure_format
            select_figure_format(self, fmt)

    def config(self, line):
        'Set InlineBackend.figure_format for inline Matplotlib plots.'
        name,eq,value = line.partition('=')
        if not eq or name.strip() != 'InlineBackend.figure_format':
            raise UsageError('ipycore only supports %config InlineBackend.figure_format = value. Other settings require full IPython.')
        self._set_figure_format(eval(value.strip(), self.user_ns))

    def matplotlib(self, line):
        'Enable inline figure display.'
        if line.strip() not in ('','inline'): raise UsageError('ipycore supports %matplotlib inline. Other backends require full IPython.')
        from .inline import configure_inline_support
        configure_inline_support(self)

    def pinfo(self, line): self._pinfo(line, detail_level=0)
    def pinfo2(self, line): self._pinfo(line, detail_level=1)

    def timeit(self, line='', cell=None, local_ns=None):
        """Time a statement or cell. On %%timeit the header runs as untimed setup.

        -n loops, -r repeats, -t wall time, -c process CPU time, -p significant digits, -q quiet, -o return the result, -v NAME save it.
        """
        # getopt stops at the first operand. Take the remaining *source*, preserving Python quotes, comments and whitespace.
        args = line.split()
        opts, rest = _opts(args, 'n:r:tcp:qov:')
        stmt = line.split(None, len(args)-len(rest))[-1] if rest else ''
        if not stmt and cell is None: return
        number = int(opts.get('-n', 0))
        repeat = int(opts.get('-r', max(timeit.default_repeat, 7)))
        precision = int(opts.get('-p', 3))
        timefunc = timeit.default_timer
        if '-t' in opts: timefunc = time.time
        if '-c' in opts: timefunc = clock
        timer = timeit.Timer(timer=timefunc)
        transform, compile = self.transform_cell, self.compile
        ast_setup = compile.ast_parse('pass' if cell is None else transform(stmt))
        ast_stmt = compile.ast_parse(transform(stmt if cell is None else cell))

        # A return or break might compile inside the timer but is illegal in a normal cell.
        compile(ast_setup, '<magic-timeit-setup>', 'exec')
        compile(ast_stmt, '<magic-timeit-stmt>', 'exec')
        template = ast.parse('''def inner(_it, _timer):
    setup
    _t0 = _timer()
    for _i in _it:
        stmt
    _t1 = _timer()
    return _t1 - _t0
''')
        timing_ast = ast.fix_missing_locations(TimeitTemplateFiller(ast_setup, ast_stmt).visit(template))
        t0 = clock()
        code = compile(timing_ast, '<magic-timeit>', 'exec')
        tc = clock()-t0
        ns = {}
        glob = self.user_ns if local_ns is None or local_ns is self.user_ns else {**self.user_ns, **local_ns}
        exec(code, glob, ns)
        timer.inner = ns['inner']

        if number == 0:
            for index in range(10):
                number = 10 ** index
                if timer.timeit(number) >= 0.2: break
        runs = timer.repeat(repeat, number)
        best,worst = min(runs)/number,max(runs)/number
        result = TimeitResult(number, repeat, best, worst, runs, tc, precision)
        if '-q' not in opts:
            if worst > 4*best and best > 0 and worst > 1e-6:
                print(f'The slowest run took {worst/best:.2f} times longer than the fastest. This could mean that an intermediate result is being cached.')
            print(result)
            if tc > 0.1: print(f'Compiler time: {tc:.2f} s')
        if '-v' in opts: self.user_ns[opts['-v']] = result
        if '-o' in opts: return result

    def time(self, line='', cell=None, local_ns=None):
        'Print CPU and wall time and return the last expression; --no-raise-error suppresses ordinary runtime exceptions.'
        try: opts, extra = _time_args.parse_known_args(arg_split(line, strict=False))
        except argparse.ArgumentError as e: raise UsageError(str(e)) from e
        if opts.no_raise_error: line = ' '.join(extra)
        if cell is not None and line: raise UsageError("Can't use statement directly after '%%time'!")
        src = line if cell is None else cell
        tree = self.compile.ast_parse(self.transform_cell(src))
        expr = ast.Expression(tree.body.pop().value) if tree.body and isinstance(tree.body[-1], ast.Expr) else None
        code = self.compile(tree, '<timed exec>', 'exec') if tree.body else None
        value = self.compile(expr, '<timed eval>', 'eval') if expr else None
        wall, (user, system) = time.perf_counter(), clock2()
        error = out = None
        try:
            if code: exec(code, self.user_ns, local_ns)
            out = eval(value, self.user_ns, local_ns) if value else None
        except (Exception, KeyboardInterrupt) as e:
            if isinstance(e, KeyboardInterrupt) or not opts.no_raise_error: error = e
        end_user,end_sys = clock2()
        user,system = end_user-user,end_sys-system
        split = f'user {_format_time(user)}, sys: {_format_time(system)}, ' if sys.platform != 'win32' else ''
        print(f'CPU times: {split}total: {_format_time(user+system)}')
        print(f'Wall time: {_format_time(time.perf_counter()-wall)}')
        if error is not None: raise error
        if not semicolon_at_end_of_expression(src): return out

    timeit._ipython_magic_no_var_expand = time._ipython_magic_no_var_expand = True
    timeit.needs_local_scope = time.needs_local_scope = True
