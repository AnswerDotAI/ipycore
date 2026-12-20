# Adapted from IPython/tests/{test_oinspect,test_page,test_hooks}.py (BSD-3-Clause).
import pytest

from ipycore import capture_output
from ipycore.error import TryNext
from ipycore.page import as_hook, page


@pytest.mark.parametrize('source,expected', [
    ('%pinfo container[0]', 'First entry'),
    ('container[0]?', 'First entry'),
    ('container[-1]?', 'Last entry')])
def test_indexed_help(ip, capsys, source, expected):
    def first():
        'First entry'
    def last():
        'Last entry'
    ip.user_ns['container'] = [first, last]
    ip.run_cell(source).raise_error()
    assert expected in capsys.readouterr().out


def test_pinfo_skips_getattr(ip, capsys):
    seen = []
    class ExprLike:
        def __getattr__(self, name):
            seen.append(name)
            return self
    ip.user_ns['expr'] = ExprLike()
    ip.run_cell('expr.some_attr?').raise_error()
    assert not seen and 'not found' in capsys.readouterr().out


def test_pager_hook_priority_and_fallback(ip):
    def summary(data, **kwargs):
        if not isinstance(data, str): raise TryNext
        print(data.splitlines()[0])

    ip.set_hook('show_in_pager', as_hook(summary), priority=10)
    bundle = {'text/plain': 'details', 'text/html': '<b>details</b>'}
    with ip.builtin_trap(), capture_output() as cap:
        page('Heading\nBody')
        page(bundle)
    assert cap.stdout == 'Heading\n'
    assert [o.data for o in cap.outputs] == [bundle]


def test_pinfo_bool_raise(ip):
    class RaiseBool:
        attr = None
        def __bool__(self): raise ValueError('pinfo should not access this method')
    ip.user_ns['raise_bool'] = RaiseBool()
    ip.run_cell('raise_bool.attr?').raise_error()


@pytest.mark.parametrize('source', ['type?', 'str.format?', 'str.format??'])
def test_pinfo_type_and_docstring_no_source(ip, source, capsys):
    ip.run_cell(source).raise_error()
    assert ('formatted' if 'format' in source else 'type') in capsys.readouterr().out.lower()


def test_pinfo_docstring_and_source(ip, capsys):
    def foo():
        'foo has a docstring'
    ip.user_ns['foo'] = foo
    ip.run_cell('foo?').raise_error()
    assert 'foo has a docstring' in capsys.readouterr().out
    ip.run_cell('foo??').raise_error()
    assert 'def foo()' in capsys.readouterr().out


def test_pinfo_property_and_nested_dotted_name(ip, capsys):
    class A:
        @property
        def foo(self):
            'property on A'
            raise NotImplementedError
    a = A()
    a.a = A()
    a.__dict__['foo'] = 'baz'
    ip.user_ns['a'] = a
    for source in ['a.foo?', 'a.a.foo?']:
        ip.run_cell(source).raise_error()
        assert 'property on A' in capsys.readouterr().out


def test_line_cell_info(ip, capsys):
    def line_foo(line):
        'I am line foo'
    def cell_foo(line, cell):
        'I am cell foo'
    ip.register_magic_function(line_foo, 'line','foo')
    ip.register_magic_function(cell_foo, 'cell','foo')
    for name, doc in [('foo','I am line foo'),('%foo','I am line foo'),('%%foo','I am cell foo')]:
        ip.run_line_magic('pinfo', name)
        assert doc in capsys.readouterr().out
    ip.run_line_magic('pinfo2', '%foo')
    assert 'def line_foo' in capsys.readouterr().out


def test_class_and_keyword_only_signatures(ip, capsys):
    from inspect import Signature, Parameter
    class HasSignature:
        __signature__ = Signature([Parameter('test', Parameter.POSITIONAL_OR_KEYWORD)])
    def f_kwarg(pos, *, kwonly): pass
    for obj, expected in [(HasSignature, 'HasSignature(test)'), (f_kwarg, 'f_kwarg(pos, *, kwonly)')]:
        ip.user_ns[obj.__name__] = obj
        ip.run_line_magic('pinfo', obj.__name__)
        assert expected in capsys.readouterr().out


def test_ofind_slotted_attributes(ip, capsys):
    class A:
        __slots__ = ['foo']
    a = A()
    a.foo = 'bar'
    ip.user_ns.update(a=a, value=a.foo)
    ip.run_line_magic('pinfo','value')
    docs = capsys.readouterr().out
    ip.run_line_magic('pinfo','a.foo')
    out = capsys.readouterr().out
    assert out.startswith('a.foo: str\n') and out.splitlines()[1:] == docs.splitlines()[1:]
    ip.run_line_magic('pinfo','a.bar')
    assert 'not found' in capsys.readouterr().out

