'Built-in line and cell magics and foreground shell command execution for ipycore.'
# Copyright (c) IPython Development Team.
# Distributed under the terms of the Modified BSD License.

import argparse, ast, asyncio, gc, os, re, shlex, signal, sys, time
from contextlib import asynccontextmanager, suppress
from functools import partial
from getopt import getopt, GetoptError
from pathlib import Path
from subprocess import CalledProcessError, DEVNULL, PIPE, STDOUT
from fastcore.aio import aproc, aiter_text

from .display import HTML, Javascript, Latex, Markdown, SVG, capture_output, display, semicolon_at_end_of_expression
from .error import UsageError
from .magic import needs_local_scope, no_var_expand
from .script import arg_split, run_script, script_argv
from .text import SList
from .timing import _DEFAULT_REPEAT, _compile_timer, _format_time, _print_timeit, _run_timer, clock, clock2

__all__ = ['BuiltinMagics']


_time_args = argparse.ArgumentParser(add_help=False, exit_on_error=False)
_time_args.add_argument('--no-raise-error', action='store_true')


def _opts(args, short='', long=()):
    try: options, rest = getopt(args, short, long)
    except GetoptError as e: raise UsageError(str(e)) from e
    return dict(options), rest


def _timeit_args(line):
    # getopt stops at the first operand. Take the remaining *source*, preserving Python quotes, comments and whitespace.
    args = line.split()
    opts, rest = _opts(args, 'n:r:tcp:qov:')
    return opts, line.split(None, len(args)-len(rest))[-1] if rest else ''


def _foreground(cmd):
    if cmd.rstrip().endswith('&'): raise OSError('Background processes not supported.')
    if os.name == 'nt': return os.environ.get('COMSPEC', 'cmd.exe'), '/c', cmd
    return os.environ.get('SHELL') or '/bin/sh', '-c', cmd


def _write_flush(dest, text):
    if text:
        dest.write(text)
        dest.flush()


async def _stream_output(stream, dest):
    async for text in aiter_text(stream): _write_flush(dest, text)


def _display_magic(cls, line, cell):
    if line: raise UsageError(f'%%{cls.__name__.lower()} does not take arguments')
    display(cls(cell))


async def _wait_group_gone(proc, timeout=0.2):
    deadline = time.monotonic() + timeout
    if proc.returncode is None:
        with suppress(TimeoutError): await asyncio.wait_for(proc.wait(), timeout)
    while True:
        try: os.killpg(proc.pid, 0)
        except ProcessLookupError: return
        rem = deadline - time.monotonic()
        if rem <= 0: return
        await asyncio.sleep(min(0.01, rem))


@asynccontextmanager
async def _command(shell, proc):
    "Interrupt the command's process group before aproc reaps its direct child."
    with shell._wrap_command(proc):
        try: yield
        except BaseException:
            if os.name == 'posix':
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGINT)
                    # A background child or pipeline may outlive its shell and keep pipes open.
                    try: await _wait_group_gone(proc, 0.2)
                    finally:
                        with suppress(ProcessLookupError): os.killpg(proc.pid, signal.SIGKILL)
            raise


async def _run_command(shell, cmd, cell=None, capture=False):
    # Let synchronous run() reject suspension before creating a child.
    await asyncio.sleep(0)
    stdin, stderr = (DEVNULL, STDOUT) if cell is None else (PIPE, PIPE)
    group = 0 if os.name == 'posix' else None
    async with aproc(*cmd, stdin=stdin, stdout=PIPE, stderr=stderr, process_group=group) as proc, _command(shell, proc):
        if capture:
            data,_ = await proc.communicate()
            return SList(data.decode(errors='replace').splitlines())
        if cell is not None:
            proc.stdin.write(cell.encode())
            proc.stdin.close()
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(_stream_output(proc.stdout, sys.stdout))
            if proc.stderr is not None: tasks.create_task(_stream_output(proc.stderr, sys.stderr))
        return await proc.wait()


class BuiltinMagics:
    'Built-in line and cell magics registered into a Shell magic table.'
    def __init__(self, shell):
        self.shell = shell
        line, cell = shell.magics['line'], shell.magics['cell']
        for name in ('pwd', 'cd', 'env', 'set_env', 'matplotlib', 'config', 'pinfo', 'pinfo2',
            'time', 'timeit', 'who_ls', 'who', 'whos', 'lsmagic', 'load_ext', 'unload_ext', 'reload_ext'):
            line[name] = getattr(self, name)
        line['run'] = self._run_script
        line['reset'] = self._soft_reset
        for name in ('capture', 'html', 'writefile', 'time', 'timeit'): cell[name] = getattr(self, name)
        for name in ('sh', 'bash'): cell[name] = partial(self._script, name)
        for cls in (Javascript, Latex, Markdown, SVG): cell[cls.__name__.lower()] = partial(_display_magic, cls)
        cell['js'] = cell['javascript']

    def load_ext(self, module_str):
        'Load an extension by module name.'
        module_str = module_str.strip()
        if not module_str: raise UsageError('Missing module name.')
        res = self.shell.extension_manager.load_extension(module_str)
        if res == 'already loaded':
            print(f'The {module_str} extension is already loaded. To reload it, use:')
            print(f'  %reload_ext {module_str}')
        elif res == 'no load function': print(f'The {module_str} module is not an IPython extension.')

    def unload_ext(self, module_str):
        'Unload an extension by module name.'
        module_str = module_str.strip()
        if not module_str: raise UsageError('Missing module name.')
        res = self.shell.extension_manager.unload_extension(module_str)
        if res == 'no unload function': print(f"The {module_str} extension doesn't define how to unload it.")
        elif res == 'not loaded': print(f'The {module_str} extension is not loaded.')

    def reload_ext(self, module_str):
        'Reload an extension by module name.'
        module_str = module_str.strip()
        if not module_str: raise UsageError('Missing module name.')
        self.shell.extension_manager.reload_extension(module_str)

    def lsmagic(self, line=''):
        'List registered line and cell magics. Use -j or --json to return a dictionary.'
        opts, rest = _opts(shlex.split(line), 'j', ['json'])
        if rest: raise UsageError(f'Unrecognized arguments: {" ".join(rest)}')
        magics = self.shell.magics
        if opts:
            return {kind:{name:type(fn.__self__).__name__ if hasattr(fn, '__self__') else 'Other' for name,fn in funcs.items()}
                for kind,funcs in magics.items()}
        out = []
        for kind, prefix in (('line','%'), ('cell','%%')):
            out += [f'Available {kind} magics:', '  '.join(prefix+k for k in sorted(magics[kind])), '']
        return '\n'.join(out + ['Automagic is OFF, % prefix IS needed for line magics.'])

    def _run_script(self, line):
        'Run a Python script as __main__ and copy its variables to the shell; -i uses the live namespace.'
        tokens = script_argv(line)
        opts, files = _opts([arg for arg,_ in tokens], 'i')
        if not files: raise UsageError('%run requires a Python script filename.')
        if files[0].lower().endswith(('.ipy', '.ipynb')): raise UsageError('Running IPython scripts or notebooks requires full IPython.')
        run_script(self.shell, tokens[-len(files):], '-i' in opts)

    def who_ls(self, line=''):
        'Return sorted user variables, optionally restricted to the given type names.'
        return sorted(self.shell.user_vars(line))

    def _soft_reset(self, line):
        'Remove names listed by %who_ls. Only the forced soft form, %reset -sf, is supported.'
        opts, args = _opts(shlex.split(line), 'sf')
        if args or set(opts) != {'-s', '-f'}: raise UsageError('ipycore supports only a forced soft reset: %reset -sf.')
        for name in self.who_ls(): del self.shell.ns[name]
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
        values = [self.shell.ns[n] for n in names]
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

    async def _script(self, shell_bin, line, cell):
        cmd = [shell_bin, *shlex.split(line)]
        if code := await _run_command(self.shell, cmd, cell): raise CalledProcessError(code, cmd)

    def pwd(self, line): return os.getcwd()

    def cd(self, line):
        opts, path = _opts(shlex.split(line), 'q')
        try: os.chdir(os.path.expanduser(' '.join(path) or '~'))
        except OSError as e:
            print(e)
            return
        cwd = Path.cwd()
        self.shell.history_manager.dir_hist.append(cwd)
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
        with capture_output(*cap_args) as io: res = await self.shell.arun(cell)
        if isinstance(res.error, KeyboardInterrupt): raise res.error
        if args:
            if semicolon_at_end_of_expression(cell): self.shell.ns.pop(args[0], None)
            else: self.shell.ns[args[0]] = io

    def config(self, line):
        'Set InlineBackend.figure_format for inline Matplotlib plots.'
        name,eq,value = line.partition('=')
        if not eq or name.strip() != 'InlineBackend.figure_format':
            raise UsageError('ipycore only supports %config InlineBackend.figure_format = value. Other settings require full IPython.')
        self.shell._set_figure_format(eval(value.strip(), self.shell.ns))

    def matplotlib(self, line):
        'Enable inline figure display.'
        if line.strip() not in ('','inline'): raise UsageError('ipycore supports %matplotlib inline. Other backends require full IPython.')
        self.shell.enable_inline()

    def pinfo(self, line): self.shell._pinfo(line, detail_level=0)
    def pinfo2(self, line): self.shell._pinfo(line, detail_level=1)

    @no_var_expand
    @needs_local_scope
    def timeit(self, line='', cell=None, local_ns=None):
        """Time a statement or cell. On %%timeit the header runs as untimed setup.

        -n loops, -r repeats, -t wall time, -c process CPU time, -p significant digits, -q quiet, -o return the result, -v NAME save it.
        """
        opts, stmt = _timeit_args(line)
        if not stmt and cell is None: return
        number, repeat, precision = int(opts.get('-n', 0)), int(opts.get('-r', _DEFAULT_REPEAT)), int(opts.get('-p', 3))
        setup_src = 'pass' if cell is None else self.shell.transform_cell(stmt)
        stmt_src = self.shell.transform_cell(stmt if cell is None else cell)
        timefunc = None
        if '-t' in opts: timefunc = time.time
        if '-c' in opts: timefunc = clock
        ns = self.shell.ns
        glob = ns if local_ns is None or local_ns is ns else {**ns, **local_ns}
        timer, tc = _compile_timer(self.shell.compile, setup_src, stmt_src, glob, timefunc)
        result = _run_timer(timer, number, repeat, tc, precision)
        if '-q' not in opts: _print_timeit(result)
        if '-v' in opts: ns[opts['-v']] = result
        if '-o' in opts: return result

    @no_var_expand
    @needs_local_scope
    def time(self, line='', cell=None, local_ns=None):
        'Print CPU and wall time and return the last expression; --no-raise-error suppresses ordinary runtime exceptions.'
        try: opts, extra = _time_args.parse_known_args(arg_split(line, strict=False))
        except argparse.ArgumentError as e: raise UsageError(str(e)) from e
        if opts.no_raise_error: line = ' '.join(extra)
        if cell is not None and line: raise UsageError("Can't use statement directly after '%%time'!")
        src = line if cell is None else cell
        comp = self.shell.compile
        tree = comp.ast_parse(self.shell.transform_cell(src))
        expr = ast.Expression(tree.body.pop().value) if tree.body and isinstance(tree.body[-1], ast.Expr) else None
        code = comp(tree, '<timed exec>', 'exec') if tree.body else None
        value = comp(expr, '<timed eval>', 'eval') if expr else None
        wall, (user, system) = time.perf_counter(), clock2()
        error = out = None
        try:
            if code: exec(code, self.shell.ns, local_ns)
            out = eval(value, self.shell.ns, local_ns) if value else None
        except (Exception, KeyboardInterrupt) as e:
            if isinstance(e, KeyboardInterrupt) or not opts.no_raise_error: error = e
        end_user,end_sys = clock2()
        user,system = end_user-user,end_sys-system
        split = f'user {_format_time(user)}, sys: {_format_time(system)}, ' if sys.platform != 'win32' else ''
        print(f'CPU times: {split}total: {_format_time(user+system)}')
        print(f'Wall time: {_format_time(time.perf_counter()-wall)}')
        if error is not None: raise error
        if not semicolon_at_end_of_expression(src): return out
