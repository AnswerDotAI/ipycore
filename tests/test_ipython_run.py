'Selected plain-script cases from IPython/tests/test_run.py and test_process.py.'
# Copyright (c) IPython Development Team. BSD-3-Clause.
import builtins, sys
import pytest
from ipycore import Shell
from ipycore.magics import UsageError


def test_run_second(ip, tmp_path):
    script, empty = tmp_path/'first.py', tmp_path/'second.py'
    (tmp_path/'run_local_helper.py').write_text('value = 1')
    script.write_bytes(b"""# coding: latin-1
import __main__
from run_local_helper import value
script_file, main_name = __file__, __name__
class C: pass
def f(): return value, C(), 'caf\xe9'
assert __main__.C is C
assert 'interactive_only' not in globals()""")
    empty.write_text('')
    ip.user_ns.update(interactive_only=2, __file__='notebook')
    argv, main, path = sys.argv, sys.modules['__main__'], sys.path.copy()
    try:
        ip.run_line_magic('run', f'"{script.with_suffix("")}"')
        ip.run_line_magic('run', f'"{empty}"')
        value, instance, word = ip.user_ns['f']()
        assert (value, type(instance), word) == (1, ip.user_ns['C'], 'café')
        assert (ip.user_ns['main_name'], ip.user_ns['script_file'], ip.user_ns['__file__']) == ('__main__', str(script), 'notebook')
        script.write_text(f"""fresh = 'C' not in globals()
for i in range(5): get_ipython().run_line_magic('run', {str(empty)!r})
value = i""")
        ip.run_line_magic('run', f'"{script}"')
        assert ip.user_ns['fresh'] and ip.user_ns['f'].__globals__['value'] == 4
        assert ip.user_ns['__builtins__'] is builtins and sys.argv is argv and sys.modules['__main__'] is main and sys.path == path
    finally: sys.modules.pop('run_local_helper', None)


def test_run_i_and_quoted_glob(ip, tmp_path, monkeypatch):
    script = tmp_path/'show argv.py'
    script.write_text("import sys\ntotal += 1\nargs = sys.argv.copy()\nfile_seen = __file__")
    monkeypatch.chdir(tmp_path)
    for name in ('foo.txt', 'bar.txt'): (tmp_path/name).touch()
    ip.run_cell('total = 3\n%run -i "show argv.py" *.txt -x 3').raise_error()
    args = ip.user_ns['args']
    assert args[0] == 'show argv.py' and sorted(args[1:-2]) == ['bar.txt','foo.txt'] and args[-2:] == ['-x','3']
    ip.run_cell('%run -i "show argv.py" "*.txt" "two words"').raise_error()
    assert ip.user_ns['args'][1:] == ['*.txt','two words'] and ip.user_ns['total'] == 5
    assert ip.user_ns['file_seen'] == ip.user_ns['__file__'] == 'show argv.py'


@pytest.mark.parametrize('external_ns', [False, True])
def test_run_i_after_reset(tmp_path, external_ns):
    script = tmp_path/'derive.py'
    script.write_text('derived = base * 2')
    with Shell(ns={} if external_ns else None) as sh:
        for setup in ('base = 23', '%reset -sf\nbase = 42'):
            sh.run_cell(f'{setup}\n%run -i "{script}"').raise_error()
            assert sh.user_ns['derived'] == sh.user_ns['base'] * 2


def test_run_repeated_glob(ip, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path/'args.py').write_text('import sys\nargs = sys.argv[1:]')
    ip.run_line_magic('run', r'args.py *.py "*.py" a\\*.py')
    escaped = r'a\\*.py' if sys.platform == 'win32' else 'a*.py'
    assert ip.user_ns['args'] == ['args.py', '*.py', escaped]


def test_run_script_error(ip, tmp_path, capsys):
    script = tmp_path/'oops.py'
    script.write_text(r"""before = 4
def outer(): return inner()
def inner(): raise ValueError('from script')
outer()""")
    argv, main, path = sys.argv, sys.modules['__main__'], sys.path.copy()
    res = ip.run_cell(f'%run "{script}"\nbefore + 1')
    err = capsys.readouterr().err
    assert res.error_in_exec is None and res.result == 5 and 'ValueError: from script' in err and script.name in err
    assert 'in outer' in err and 'in inner' in err and '_safe_execfile' not in err
    assert sys.argv is argv and sys.modules['__main__'] is main and sys.path == path
    script.write_text('if :')
    res = ip.run_cell(f'%run "{script}"\n42')
    assert 'SyntaxError' in capsys.readouterr().err and res.result == 42 and res.error_in_exec is None
    for code in (0, 2):
        script.write_text(f"import sys\nsys.exit({code})")
        ip.run_line_magic('run', f'"{script}"')
        assert capsys.readouterr().err == ('SystemExit: 2\n' if code else '')


def test_run_mode(ip):
    with pytest.raises(UsageError, match='option -m'): ip.run_line_magic('run', '-m package')
    with pytest.raises(UsageError, match='full IPython'): ip.run_line_magic('run', 'notebook.ipynb')
