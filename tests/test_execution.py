"Cell execution adapted from IPython's test_interactiveshell and test_compilerop."
# Copyright (c) IPython Development Team. BSD-3-Clause.

import asyncio, inspect
from ipycore.interactiveshell import InteractiveShell


def test_compiler_remembers_futures_and_cell_source():
    sh = InteractiveShell()
    sh.run_cell('from __future__ import barry_as_FLUFL').raise_error()
    src = 'def different(π, x):\n    return π <> x'
    sh.run_cell(src).raise_error()
    assert inspect.getsource(sh.user_ns['different']).rstrip() == src
    assert sh.run_cell('different(2, 3)').result is True
    assert isinstance(sh.run_cell('2 <> 3', shell_futures=False).error_before_exec, SyntaxError)


def test_nested_cell_preserves_outer_result_and_module():
    sh = InteractiveShell()
    sh.run_cell('class Point: pass').raise_error()
    cell = """inner = await get_ipython().run_cell_async('Point()')
inner.result"""
    result = asyncio.run(sh.run_cell_async(cell))
    result.raise_error()
    assert result.result is sh.user_ns['inner'].result
    assert type(result.result) is sh.user_module.Point and sh.user_module.Point.__module__ == '__main__'
