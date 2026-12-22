# Adapted from IPython/tests/test_completer.py (BSD-3-Clause).
import sys, pytest


def _edits(ip, code, kind=None): return [code[:m.start]+m.text+code[m.end:] for m in ip.complete(code) if kind is None or m.type == kind]


@pytest.mark.parametrize('code,expected', [
    ('f(x=', []),
    ('# alpha', []),
    ('foo != alpha', []),
    ("open('~missing-test-user-001/file", []),
    ('./alpha', ['./alpha.py']),
    ('!cat alpha', ['!cat alpha.py']),
    ('%run alpha', ['%run alpha.py']),
    ('files = ! cat alpha', ['files = ! cat alpha.py'])])
def test_file_completion_context(ip, tmp_path, monkeypatch, code, expected):
    (tmp_path/'alpha.py').touch()
    monkeypatch.chdir(tmp_path)
    assert _edits(ip, code, 'path') == expected


@pytest.mark.parametrize('prefix,name,escaped', [
    ("open('", "foo'bar", r"foo\'bar"),
    ('open("', "foo'bar", "foo'bar"),
    ('open(f"', 'foo{bar}', 'foo{{bar}}'),
    ('!cat ', "foo'bar", "foo'bar" if sys.platform=='win32' else r"foo\'bar")])
def test_quoted_file_completion(ip, tmp_path, monkeypatch, prefix, name, escaped):
    (tmp_path/name).touch()
    monkeypatch.chdir(tmp_path)
    assert _edits(ip, prefix+'foo', 'path') == [prefix+escaped]


@pytest.mark.parametrize('src,expected', [
    ('float.as_integer', ['float.as_integer_ratio']),
    ('flo', ['float']),
    ('-invalid float.as_integer', [])])
def test_line_magic_with_code_argument(ip, src, expected):
    ip.user_ns['timeit'] = 1
    prefix = '%timeit -n 2 -r 1 '
    assert _edits(ip, prefix+src) == [prefix+s for s in expected]
