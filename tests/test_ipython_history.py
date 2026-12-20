'Adapted from IPython/tests/{test_history,test_displayhook,test_interactiveshell}.py.'
# Copyright (c) IPython Development Team. BSD-3-Clause.
import builtins, gettext
import pytest

from ipycore import Shell


@pytest.mark.parametrize("start,stop,slots", [(2, -1, [2]), (-2, None, [2, 3])])
def test_history_negative_ranges(ip, start, stop, slots):
    cells = ["a = 1", "def f():\n    return a", "b = '€Æ¾÷ß'"]
    for cell in cells: ip.run_cell(cell, store_history=True).raise_error()
    rows = ip.history_manager.get_range(start=start, stop=stop)
    assert [(n, src) for _, n, src in rows] == [(n, cells[n-1]) for n in slots]


@pytest.mark.parametrize("outputs", [("1+1",), ("1+1", "2+2")])
def test_underscore_no_overwrite_user(ip, outputs):
    ip.run_cell("_ = 42").raise_error()
    for src in outputs: ip.run_cell(src, store_history=True).raise_error()
    assert ip.user_ns["_"] == 42
    ip.run_cell("del _").raise_error()
    ip.run_cell("6+6", store_history=True).raise_error()
    assert ip.user_ns["_"] == 12


def test_underscore_no_overwrite_gettext(ip, monkeypatch):
    monkeypatch.setattr(builtins, "_", gettext.gettext, raising=False)
    ip.run_cell("3+3", store_history=True).raise_error()
    assert ip.run_cell("_").result is gettext.gettext
    assert ip.run_cell("_ = 'userset'\n_").result == "userset"


def test_semicolons_and_output_cache():
    with Shell(cache_size=1) as ip:
        ip.ast_node_interactivity = "all"
        ns, hm = ip.user_ns, ip.history_manager
        for src in ("1;", "1;1;"):
            ip.run_cell(src, store_history=True).raise_error()
            assert ns["In"][-1] == src and not ns["Out"]
        ip.run_cell("1;2", store_history=True).raise_error()
        assert ns["Out"] == {3: 2}
        ip.run_cell("3\n4\n5;", store_history=True).raise_error()
        assert ns["Out"] == {4: 4} and ns["_4"] == 4 and "_3" not in ns
        assert hm.get_range(start=4, output=True)[0][2] == ("3\n4\n5;", "4")
