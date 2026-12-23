'Adapted from IPython/tests/test_formatters.py.'
# Copyright (c) IPython Development Team. BSD-3-Clause.
from functools import partialmethod
from typing import NamedTuple

import pytest


def test_ipython_display_formatter(ip):
    catcher = []
    class SelfDisplaying:
        def _ipython_display_(self): catcher.append(self)
    class NotSelfDisplaying:
        def __repr__(self): return "NotSelfDisplaying"
        def _ipython_display_(self): raise NotImplementedError

    yes, no = SelfDisplaying(), NotSelfDisplaying()
    fmt = ip.display_formatter.format
    assert fmt(no) == ({"text/plain": repr(no)}, {})
    assert catcher == []
    assert fmt(yes) == ({}, {})
    assert catcher == [yes]


def test_pass_correct_include_exclude(ip):
    class Tester:
        def _repr_mimebundle_(self, include, exclude): return {"application/test": [include, exclude]}
    include, exclude = {"application/test", "b"}, {"b"}
    data, _ = ip.display_formatter.format(Tester(), include=include, exclude=exclude)
    assert data == {"application/test": [include, exclude]}


def test_repr_mime_failure(ip, capsys):
    class BadReprMime:
        def _repr_mimebundle_(self, include=None, exclude=None): raise RuntimeError("bad bundle")
    d, _ = ip.display_formatter.format(BadReprMime())
    assert "text/plain" in d
    assert "bad bundle" in capsys.readouterr().err


@pytest.mark.parametrize("error", [ValueError("Bad HTML"), NotImplementedError()])
def test_error_method(ip, capsys, error):
    class BadHTML:
        def _repr_html_(self): raise error
    ip.ns['obj'] = BadHTML()
    result = ip.run('obj')
    captured = capsys.readouterr()
    assert result.value is ip.ns['obj'] and captured.out
    if isinstance(error, NotImplementedError): assert result.ok and not captured.err
    else: assert result.error is error and "Bad HTML" in captured.err


def test_print_method_bound(ip):
    class MyHTML:
        def _repr_html_(self): return "hello"
    fmt = ip.display_formatter.formatters["text/html"]
    assert fmt(MyHTML) is None
    assert fmt(MyHTML()) == "hello"


def test_print_method_weird(ip):
    class TextMagicHat:
        def __getattr__(self, key): return key
    class CallableMagicHat:
        def __getattr__(self, key): return lambda: key

    fmt = ip.display_formatter.formatters["text/html"]
    assert fmt(TextMagicHat()) is None
    assert fmt(CallableMagicHat()) is None


@pytest.mark.parametrize("by_name", [False, True])
def test_for_type(ip, by_name):
    class C: pass
    fmt = ip.display_formatter.formatters["text/plain"]
    def printer(obj, pp, cycle): pp.text("foo")
    if by_name:
        assert fmt.for_type_by_name(C.__module__, C.__name__, printer) is None
        assert fmt.for_type_by_name(C.__module__, C.__name__) is printer
    else:
        assert fmt.for_type(C, printer) is None
        assert fmt.for_type(C) is printer
    assert (fmt(C()), fmt([C()])) == ("foo", "[foo]")


def test_registered_printer_error(ip, capsys):
    def broken(x): raise ValueError("bad printer")
    fmt = ip.display_formatter
    fmt.formatters["text/html"].for_type(int, broken)
    assert fmt.format(5)[0] == {"text/plain": "5"}
    assert "bad printer" in capsys.readouterr().err


def test_bad_repr_traceback(ip, capsys):
    class BadRepr:
        def __repr__(self): raise ValueError("bad repr")
        def _repr_html_(self): return "<strong>ok</strong>"
    assert ip.display_formatter.format(BadRepr())[0] == {"text/html": "<strong>ok</strong>"}
    assert "bad repr" in capsys.readouterr().err


def test_custom_repr_namedtuple_partialmethod(ip):
    class Foo(NamedTuple): pass
    Foo.__repr__ = partialmethod(lambda obj: "Hello World")
    assert ip.display_formatter.formatters["text/plain"](Foo()) == "Hello World"


def test_mimebundle_display(ip):
    class Picture:
        def _repr_pretty_(self, p, cycle): p.text("picture")
        def _repr_html_(self): return "<b>picture</b>"
        def _repr_png_(self): return b"individual"
        def _repr_mimebundle_(self, include, exclude): return {"image/png": b"bundle"}, {"image/png": {"width": 20}}

    fmt, pic = ip.display_formatter, Picture()
    data, meta = fmt.format(pic)
    assert data == {"text/plain": "picture", "text/html": "<b>picture</b>", "image/png": b"bundle"}
    assert meta == {"image/png": {"width": 20}}
    assert fmt.format(pic, exclude={"image/png"}) == ({"text/plain": "picture", "text/html": "<b>picture</b>"}, {})
    fmt.formatters["image/png"].for_type(Picture, lambda o: (b"registered", {"width": 40}))
    assert fmt.format(pic, include={"image/png"}) == ({"image/png": b"registered"}, {"image/png": {"width": 40}})
