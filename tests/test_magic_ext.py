'Tests for Magics classes, decorators, magic_arguments, and ExtensionManager.'
# Adapted in part from IPython/tests/{test_magic,test_magic_arguments,test_extension}.py (BSD-3-Clause).

import argparse, importlib, os, sys

import pytest

from ipycore import Shell
from ipycore.error import UsageError
from ipycore.magic import (Magics, cell_magic, line_cell_magic, line_magic, magics_class, needs_local_scope,
    no_var_expand, output_can_be_silenced, register_cell_magic, register_line_cell_magic, register_line_magic)
from ipycore.magic_arguments import argument, argument_group, defaults, kwds, magic_arguments, parse_argstring, real_name


def test_magics_class_decorators_and_parse_options():
    class Unregistered(Magics): pass
    with pytest.raises(ValueError, match='@magics_class'): Unregistered()

    @magics_class
    class SampleMagics(Magics):
        @line_magic
        def echo(self, line): return (self.shell is not None, line)

        @line_magic('named_line')
        def _line(self, line): return f'line:{line}'

        @cell_magic('named_cell')
        def _cell(self, line, cell): return (line, cell)

        @line_cell_magic
        def both(self, line, cell=None): return ('cell' if cell is not None else 'line', line, cell)

        @line_magic
        def opts(self, line): return self.parse_options(line, 'af:', 'foo', 'bar=')

    sh = Shell()
    sh.register_magics(SampleMagics)
    assert sh.run_cell('%echo hi').result == (True, 'hi')
    assert sh.run_cell('%named_line abc').result == 'line:abc'
    assert sh.run_cell('%%named_cell hdr\nbody').result == ('hdr', 'body\n')
    assert sh.run_cell('%both x').result == ('line', 'x', None)
    assert sh.run_cell('%%both x\ny').result == ('cell', 'x', 'y\n')

    opts, rest = sh.run_cell('%opts --foo --bar=bubble -f c:\\x tail').result
    assert 'foo' in opts and opts.bar == 'bubble' and rest == 'tail'
    assert opts['f'] == ('c:x' if os.name == 'posix' else 'c:\\x')

    m = sh.magics_manager.registry['SampleMagics']
    o_list, a_list = m.parse_options('-f one -f two x y', 'f:', mode='list', list_all=True)
    assert o_list.f == ['one', 'two'] and a_list == ['x', 'y']
    with pytest.raises(UsageError): m.parse_options('--unknown', 'a')

    # Failed class body mid-definition must not contaminate the next @magics_class; subclasses inherit magics.
    with pytest.raises(RuntimeError):
        @magics_class
        class BrokenMagics(Magics):
            @line_magic
            def leaked(self, line): return 'bad'
            raise RuntimeError('boom')

    @magics_class
    class CleanChild(SampleMagics):
        @line_magic
        def extra(self, line): return f'extra:{line}'

    assert 'leaked' not in CleanChild.magics['line']
    assert 'echo' in CleanChild.magics['line'] and 'extra' in CleanChild.magics['line']


@pytest.mark.parametrize('prefix,expected', [
    (' -n1  -r 13', {'n':'1', 'r':'13'}),
    ('--bar=bubble', {'bar':'bubble'}),
    ('-f "two words"', {'f':'two words'})])
def test_parse_options_preserve_non_option_string(prefix, expected):
    @magics_class
    class Parser(Magics): pass
    code = r"""_ = 314 + foo('two  words')"""
    opts, rest = Parser().parse_options(f'{prefix} {code}', 'n:r:f:', 'bar=', preserve_non_opts=True, posix=True)
    assert opts == expected
    assert rest == code


def test_function_magic_decorators_and_flags():
    sh = Shell()
    with sh.builtin_trap():
        @register_line_magic
        @needs_local_scope
        def grab(line, local_ns=None): return local_ns[line.strip()]

        @register_line_magic('raw')
        @no_var_expand
        def _raw(line): return line

        @register_line_magic('quietable')
        @output_can_be_silenced
        def _q(line): return 99

        @register_cell_magic('qcell')
        @output_can_be_silenced
        def _qc(line, cell): return 77

        @register_line_cell_magic('dual')
        def _dual(line, cell=None): return (line, cell)

    sh.run_cell('val = "expanded"').raise_error()
    sh.run_cell('def fn():\n    secret = 42\n    res = %grab secret\n    return res').raise_error()
    assert sh.run_cell('fn()').result == 42
    assert sh.run_cell('%raw $val {val}').result == '$val {val}'
    assert sh.run_cell('%quietable 1').result == 99
    assert sh.run_cell('%quietable 1; # comment').result is None
    assert sh.run_cell('%quietable "unclosed quote').result == 99
    assert sh.run_cell('%%qcell\nx = 1').result == 77
    assert sh.run_cell('%%qcell\nx = 1;').result is None
    assert sh.run_cell('%dual a').result == ('a', None)
    assert sh.run_cell('%%dual a\nb').result == ('a', 'b\n')

    with pytest.raises(UsageError, match='%%qcell'): sh.run_line_magic('qcell', '')
    with pytest.raises(UsageError, match='%raw'): sh.run_cell_magic('raw', '', 'body')


def test_magic_arguments_parsing_and_help():
    @magic_arguments()
    @argument('-f', '--foo', help='an argument')
    @argument_group('Group')
    @argument('-b', '--bar', help='a grouped argument')
    @defaults(extra=7)
    def magic_sample(self, args):
        'A docstring.'
        return parse_argstring(magic_sample, args)

    @magic_arguments('frobnicate')
    @kwds(argument_default=argparse.SUPPRESS)
    @argument('-n', type=int)
    def magic_custom(self, args):
        'Custom name.'
        return parse_argstring(magic_custom, args)

    assert real_name(magic_sample) == 'sample'
    assert '%sample [-f FOO] [-b BAR]' in magic_sample.__doc__ and 'Group:' in magic_sample.__doc__
    assert magic_sample(None, '-f x -b y') == argparse.Namespace(foo='x', bar='y', extra=7)
    assert real_name(magic_custom) == 'frobnicate'
    assert magic_custom(None, '') == argparse.Namespace()
    assert magic_custom(None, '-n 3') == argparse.Namespace(n=3)
    parsed, rem = parse_argstring(magic_sample, '-f hi --other', partial=True)
    assert parsed.foo == 'hi' and rem == ['--other']
    with pytest.raises(UsageError): magic_custom(None, '-n notint')


def test_extension_manager_and_magics(tmp_path, monkeypatch, capsys):
    ext1 = tmp_path / 'sample_ext1.py'
    ext1.write_text('''
def load_ipython_extension(ip):
    assert get_ipython() is ip
    ip.register_magic_function(lambda line: f'v1:{line}', 'line', 'extping')
    print('ext1 load v1')

def unload_ipython_extension(ip):
    ip.magics['line'].pop('extping', None)
    print('ext1 unload')
''', encoding='utf-8')
    ext2 = tmp_path / 'sample_ext2.py'
    ext2.write_text('def load_ipython_extension(ip): print("ext2 load")\n', encoding='utf-8')

    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    sh = Shell()
    try:
        sh.run_cell('%load_ext sample_ext1').raise_error()
        assert 'ext1 load v1' in capsys.readouterr().out
        assert sh.run_cell('%extping ok').result == 'v1:ok'
        assert any(m.text == '%extping' for m in sh.complete('%extp'))

        sh.run_cell('%load_ext sample_ext1').raise_error()
        assert 'already loaded' in capsys.readouterr().out

        ext1.write_text('''
def load_ipython_extension(ip):
    ip.register_magic_function(lambda line: f'v2:{line}', 'line', 'extping')
    print('ext1 load v2')

def unload_ipython_extension(ip):
    ip.magics['line'].pop('extping', None)
    print('ext1 unload')
''', encoding='utf-8')
        sh.run_cell('%reload_ext sample_ext1').raise_error()
        out = capsys.readouterr().out
        assert 'ext1 unload' in out and 'ext1 load v2' in out
        assert sh.run_cell('%extping ok').result == 'v2:ok'

        sh.run_cell('%unload_ext sample_ext1').raise_error()
        assert 'ext1 unload' in capsys.readouterr().out
        assert sh.extension_manager.unload_extension('sample_ext1') == 'not loaded'

        sh.run_cell('%load_ext sample_ext2').raise_error()
        capsys.readouterr()
        assert sh.extension_manager.unload_extension('sample_ext2') == 'no unload function'
        assert sh.extension_manager.load_extension('sys') == 'no load function'

        # Broken local autoreload.py with missing inner import must raise rather than silently falling back.
        (tmp_path / 'autoreload.py').write_text('import nonexistent_inner_mod_xyz\n', encoding='utf-8')
        importlib.invalidate_caches()
        with pytest.raises(ModuleNotFoundError, match='nonexistent_inner_mod_xyz'): sh.extension_manager.load_extension('autoreload')
    finally:
        for name in ('sample_ext1', 'sample_ext2', 'autoreload'): sys.modules.pop(name, None)
