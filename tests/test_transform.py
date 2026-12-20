"Token and cell cases from IPython's test_inputtransformer2{,_line}.py."
# Copyright (c) IPython Development Team. BSD-3-Clause.
import pytest
from ipycore.transform import check_complete, mask_lines, transform_cell


@pytest.mark.parametrize('source, expected', [
    ("(a,\nb) = π.foo??", "get_ipython().run_line_magic('pinfo2', 'π.foo')\n"),
    ("%%foo arg\r\nliteral ! or % stays put\r\n", "get_ipython().run_cell_magic('foo', 'arg', 'literal ! or % stays put\\r\\n')\n"),
    ('!echo hi', "await get_ipython().system('echo hi')\n"),
    ('x = !echo hi', "x = await get_ipython().getoutput('echo hi')\n"),
    ('x = """literal\n%foo\n"""\nx != "!ls"  # %foo', 'x = """literal\n%foo\n"""\nx != "!ls"  # %foo\n')])
def test_transform_cell(source, expected): assert transform_cell(source) == expected


def test_mask_lines_and_cell_magics():
    assert mask_lines(['%%bash', 'echo hi']) is None
    assert mask_lines(['# leading comment', '', '%%html', '<b>hi</b>']) is None
    assert mask_lines(['    %%bash', '    echo hi']) is None
    # Cell-magic help syntax is not a whole-cell magic; mask it while keeping length.
    help_masked = mask_lines(['# note', '%%bash?'])
    assert help_masked == ['# note', '0      ']
    lines = ['x = 1', '%cd /tmp', 'y = !ls \\', '    -la', 'z = len?']
    masked = mask_lines(lines)
    assert len(masked) == len(lines) and [len(a) for a in masked] == [len(b) for b in lines]
    assert masked[0] == 'x = 1' and masked[1].startswith('0') and masked[2].startswith('y = 0') and masked[3].strip() == ''
    assert check_complete('for i in range(2):') == ('incomplete', 4)
