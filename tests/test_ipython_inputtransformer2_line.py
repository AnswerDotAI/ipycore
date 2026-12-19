# Adapted from IPython/tests/test_inputtransformer2_line.py (BSD-3-Clause).
import pytest

from ipycore import inputtransformer2 as ipt2

CELL_MAGIC = (
    """\
%%foo arg
body 1
body 2
""",
    """\
get_ipython().run_cell_magic('foo', 'arg', 'body 1\\nbody 2\\n')
""")


def test_cell_magic():
    sample, expected = CELL_MAGIC
    assert ipt2.cell_magic(sample.splitlines(keepends=True)) == expected.splitlines(keepends=True)

INDENT_SPACES = (
    """\
     if True:
        a = 3
""",
    """\
if True:
   a = 3
""")

INDENT_TABS = (
    """\
\tif True:
\t\tb = 4
""",
    """\
if True:
\tb = 4
""")


@pytest.mark.parametrize("sample,expected", [INDENT_SPACES, INDENT_TABS])
def test_leading_indent(sample, expected):
    assert ipt2.leading_indent(sample.splitlines(keepends=True)) == expected.splitlines(keepends=True)


INDENT_SPACES_COMMENT = (
    """\
    # comment
if True:
    a = 3
""",
    """\
    # comment
if True:
    a = 3
""")

INDENT_TABS_COMMENT = (
    """\
\t# comment
if True:
\tb = 4
""",
    """\
\t# comment
if True:
\tb = 4
""")


INDENTED_CODE_WITH_ALIGNED_COMMENT = (
    """\
    # comment
    x = 1
    print(x)
""",
    """\
# comment
x = 1
print(x)
""")


@pytest.mark.parametrize(
    "sample, expected",
    [INDENT_SPACES_COMMENT, INDENT_TABS_COMMENT, INDENTED_CODE_WITH_ALIGNED_COMMENT])
def test_leading_indent_comment(sample, expected):
    assert ipt2.leading_indent(sample.splitlines(keepends=True)) == expected.splitlines(
        keepends=True)


CELL_MAGIC_WITH_LEAD = (
    """\

# explain
%%foo arg
body 1
""",
    """\

# explain
get_ipython().run_cell_magic('foo', 'arg', 'body 1\\n')
""")


def test_cell_magic_preserves_leading_lines():
    sample, expected = CELL_MAGIC_WITH_LEAD
    assert ipt2.cell_magic(sample.splitlines(keepends=True)) == expected.splitlines(keepends=True)


CRLF_MAGIC = (["%%ls\r\n"], ["get_ipython().run_cell_magic('ls', '', '')\n"])


def test_crlf_magic():
    sample, expected = CRLF_MAGIC
    assert ipt2.cell_magic(sample) == expected
