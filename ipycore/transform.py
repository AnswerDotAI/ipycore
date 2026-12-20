'Notebook syntax transforms (`%`, `%%`, `!`, `?`), completeness checks, and source masking.'
# Adapted from IPython/core/inputtransformer2.py and IPython/utils/tokenutil.py (BSD-3-Clause).

import ast, codeop, re, sys, tokenize, warnings
from textwrap import dedent
from tokenize import TokenInfo

__all__ = ['TransformerManager', 'TokenTransformBase', 'MagicAssign', 'SystemAssign', 'EscapedCommand', 'HelpEnd',
           'leading_indent', 'cell_magic', 'make_tokens_by_line',
           'generate_tokens_catch_errors', 'has_sunken_brackets', 'find_last_indent', 'compile_command',
           'transform_cell', 'check_complete', 'mask_lines']

_indent_re = re.compile(r'^[ \t]+')
_default_manager = None


def generate_tokens_catch_errors(readline, extra_errors_to_catch: list[str] | None = None):
    default_errors_to_catch = ["unterminated string literal", "invalid non-printable character", "after line continuation character"]
    assert extra_errors_to_catch is None or isinstance(extra_errors_to_catch, list)
    errors_to_catch = default_errors_to_catch + (extra_errors_to_catch or [])

    tokens = []
    try:
        for token in tokenize.generate_tokens(readline):
            tokens.append(token)
            yield token
    except tokenize.TokenError as exc:
        if any(error in exc.args[0] for error in errors_to_catch):
            if tokens:
                start = tokens[-1].start[0], tokens[-1].end[0]
                end = start
                line = tokens[-1].line
            else:
                start = end = (1, 0)
                line = ""
            yield TokenInfo(tokenize.ERRORTOKEN, "", start, end, line)
        else:
            # Catch EOF
            raise


def leading_indent(lines):
    """Remove leading indentation.

    Removes the minimum common leading indentation from all lines.
    """
    if not lines: return lines
    return dedent("".join(lines)).splitlines(keepends=True)


def _cell_magic_idx(lines):
    i = next((i for i, l in enumerate(lines) if l.strip() and not l.lstrip().startswith('#')), None)
    return i if i is not None and lines[i].startswith('%%') and not re.match(r'%%\w+\?', lines[i]) else None


def cell_magic(lines):
    if (i := _cell_magic_idx(lines)) is None: return lines
    magic_name, _, first_line = lines[i][2:].rstrip().partition(" ")
    body = "".join(lines[i + 1:])
    return lines[:i] + ["get_ipython().run_cell_magic(%r, %r, %r)\n" % (magic_name, first_line, body)]


def _find_assign_op(token_line) -> int | None:
    """Get the index of the first assignment in the line ('=' not inside brackets)

    Note: We don't try to support multiple special assignment (a = b = %foo)
    """
    paren_level = 0
    for i, ti in enumerate(token_line):
        s = ti.string
        if s == "=" and paren_level == 0: return i
        if s in {"(", "[", "{"}: paren_level += 1
        elif s in {")", "]", "}"}:
            if paren_level > 0: paren_level -= 1
    return None


def find_end_of_continued_line(lines, start_line: int):
    """Find the last line of a line explicitly extended using backslashes.

    Uses 0-indexed line numbers.
    """
    end_line = start_line
    while lines[end_line].endswith("\\\n"):
        end_line += 1
        if end_line >= len(lines): break
    return end_line


def assemble_continued_line(lines, start: tuple[int, int], end_line: int):
    r"""Assemble a single line from multiple continued line pieces

    Continued lines are lines ending in ``\``, and the line following the last ``\`` in the block.

    This uses 0-indexed line numbers. *start* is (lineno, colno).

    Used to allow ``%magic`` and ``!system`` commands to be continued over multiple lines.
    """
    parts = [lines[start[0]][start[1] :]] + lines[start[0] + 1 : end_line + 1]
    return " ".join(
        [p.rstrip()[:-1] for p in parts[:-1]]  # Strip backslash+newline
        + [parts[-1].rstrip()]
    )  # Strip newline from last line


class TokenTransformBase:
    """Base class for transformations which examine tokens.

    The priority attribute selects which transformation to apply if multiple transformers match in the same place. Lower numbers have higher priority.
    """

    # Lower numbers -> higher priority (for matches in the same location)
    priority = 10

    def sortby(self): return self.start_line, self.start_col, self.priority

    def __init__(self, start):
        self.start_line = start[0] - 1  # Shift from 1-index to 0-index
        self.start_col = start[1]

    @classmethod
    def find(cls, tokens_by_line):
        'Find one instance of special syntax in `tokens_by_line`, or return None.'
        raise NotImplementedError

    def transform(self, lines: list[str]):
        'Transform one instance of special syntax found by `find()`.'
        raise NotImplementedError

    def _rewrite_line(self, lines, translate):
        "Translate the escaped part of a continued line, keeping its assignment or indentation."
        start, col = self.start_line, self.start_col
        end = find_end_of_continued_line(lines, start)
        command = assemble_continued_line(lines, (start, col), end)
        return lines[:start] + [lines[start][:col] + translate(command) + "\n"] + lines[end+1:]


class MagicAssign(TokenTransformBase):
    'Transformer for assignments from magics (a = %foo)'

    @classmethod
    def find(cls, tokens_by_line):
        'Find the first magic assignment (a = %foo) in the cell.'
        for line in tokens_by_line:
            assign_ix = _find_assign_op(line)
            if (
                (assign_ix is not None)
                and (len(line) > assign_ix + 2)
                and (line[assign_ix + 1].string == "%")
                and (line[assign_ix + 2].type == tokenize.NAME)
            ):
                return cls(line[assign_ix + 1].start)

    def transform(self, lines): return self._rewrite_line(lines, lambda rhs: _tr_magic(rhs[1:]))


class SystemAssign(TokenTransformBase):
    'Transformer for assignments from system commands (a = !foo)'

    @classmethod
    def find_pre_312(cls, tokens_by_line):
        for line in tokens_by_line:
            assign_ix = _find_assign_op(line)
            if (
                (assign_ix is not None)
                and not line[assign_ix].line.strip().startswith("=")
                and (len(line) >= assign_ix + 2)
                and (line[assign_ix + 1].type == tokenize.ERRORTOKEN)
            ):
                ix = assign_ix + 1
                while ix < len(line) and line[ix].type == tokenize.ERRORTOKEN:
                    if line[ix].string == "!": return cls(line[ix].start)
                    elif not line[ix].string.isspace(): break
                    ix += 1

    @classmethod
    def find_post_312(cls, tokens_by_line):
        for line in tokens_by_line:
            assign_ix = _find_assign_op(line)
            if (
                (assign_ix is not None)
                and not line[assign_ix].line.strip().startswith("=")
                and (len(line) >= assign_ix + 2)
                and (line[assign_ix + 1].type == tokenize.OP)
                and (line[assign_ix + 1].string == "!")
            ):
                return cls(line[assign_ix + 1].start)

    @classmethod
    def find(cls, tokens_by_line):
        'Find the first system assignment (a = !foo) in the cell.'
        if sys.version_info < (3, 12): return cls.find_pre_312(tokens_by_line)
        return cls.find_post_312(tokens_by_line)

    def transform(self, lines): return self._rewrite_line(lines, lambda rhs: tr[ESC_SH_CAP](rhs[1:]))


ESC_SHELL = "!"  # Send line to underlying system shell
ESC_SH_CAP = "!!"  # Send line to system shell and capture output
ESC_HELP = "?"  # Find information about object
ESC_HELP2 = "??"  # Find extra-detailed information about object
ESC_MAGIC = "%"  # Call magic function
ESCAPE_SINGLES = {"!", "?", "%"}
ESCAPE_DOUBLES = {"!!", "??"}  # %% (cell magic) is handled separately


def _make_help_call(target, esc):
    if not target: return "get_ipython().show_usage()"
    method = "pinfo2" if esc == "??" else "pinfo"
    return f"get_ipython().run_line_magic({method!r}, {target!r})"


def _tr_magic(content):
    "Translate lines escaped with a percent sign: %"
    name, _, args = content.partition(" ")
    return "get_ipython().run_line_magic({!r}, {!r})".format(name, args)


tr = {ESC_SHELL: "await get_ipython().system({!r})".format, ESC_SH_CAP: "await get_ipython().getoutput({!r})".format,
    ESC_HELP: lambda content: _make_help_call(content, "?"), ESC_HELP2: lambda content: _make_help_call(content, "??"), ESC_MAGIC: _tr_magic}


class EscapedCommand(TokenTransformBase):
    'Transformer for escaped commands like %foo and !foo.'

    @classmethod
    def find(cls, tokens_by_line):
        'Find the first escaped command (%foo, !foo, etc.) in the cell.'
        for line in tokens_by_line:
            if not line: continue
            ix = 0
            ll = len(line)
            while ll > ix and line[ix].type in {tokenize.INDENT, tokenize.DEDENT}: ix += 1
            if ix >= ll: continue
            if line[ix].string in ESCAPE_SINGLES: return cls(line[ix].start)

    def transform(self, lines):
        def translate(line):
            escape = line[:2] if line[:2] in ESCAPE_DOUBLES else line[:1]
            return tr[escape](line[len(escape):])
        return self._rewrite_line(lines, translate)


_help_end_re = re.compile(r"(?<![\w.*])(%{0,2}[^\W\d]\w*(?:\.[^\W\d]\w*|\[[+-]?\d+\])*)(\?\??)$")


class HelpEnd(TokenTransformBase):
    'Transformer for help syntax: obj? and obj??'

    # Higher priority (lower number) than EscapedCommand so inspecting magics (%foo?) works.
    priority = 5

    def __init__(self, start, q_locn):
        super().__init__(start)
        self.q_line = q_locn[0] - 1  # Shift from 1-indexed to 0-indexed
        self.q_col = q_locn[1]

    @classmethod
    def find(cls, tokens_by_line):
        'Find the first help command (foo?) in the cell.'
        for line in tokens_by_line:
            # Last token is NEWLINE; look at last but one
            if len(line) > 2 and line[-2].string == "?":
                ix = 0
                while line[ix].type in {tokenize.INDENT, tokenize.DEDENT}: ix += 1
                return cls(line[ix].start, line[-2].start)

    def transform(self, lines):
        'Transform a help command found by the ``find()`` classmethod.'
        piece = "".join(lines[self.start_line : self.q_line + 1])
        indent, content = piece[: self.start_col], piece[self.start_col :]
        lines_before = lines[: self.start_line]
        lines_after = lines[self.q_line + 1 :]

        m = _help_end_re.search(content)
        if not m: raise SyntaxError(content)
        call = _make_help_call(*m.groups())
        new_line = indent + call + "\n"
        return lines_before + [new_line] + lines_after


def make_tokens_by_line(lines: list[str]):
    "Group tokens by logical line, keeping multiline expressions and strings together. Pass `source.splitlines(keepends=True)`."
    NEWLINE, NL = tokenize.NEWLINE, tokenize.NL
    tokens_by_line = [[]]
    if len(lines) > 1 and not lines[0].endswith(("\n", "\r", "\r\n", "\x0b", "\x0c")):
        warnings.warn("`make_tokens_by_line` received a list of lines which do not have lineending markers ('\\n', '\\r', '\\r\\n', '\\x0b', '\\x0c'), behavior will be unspecified", stacklevel=2)
    parenlev = 0
    try:
        for token in generate_tokens_catch_errors(
            iter(lines).__next__, extra_errors_to_catch=["expected EOF"]
        ):
            tokens_by_line[-1].append(token)
            if (token.type == NEWLINE) or ((token.type == NL) and (parenlev <= 0)): tokens_by_line.append([])
            elif token.string in {"(", "[", "{"}: parenlev += 1
            elif token.string in {")", "]", "}"}:
                if parenlev > 0: parenlev -= 1
    except tokenize.TokenError: pass

    if not tokens_by_line[-1]: tokens_by_line.pop()
    return tokens_by_line


def has_sunken_brackets(tokens: list[TokenInfo]) -> bool:
    'Check if the depth of brackets in the list of tokens drops below 0.'
    parenlev = 0
    for token in tokens:
        if token.string in {'(', '[', '{'}: parenlev += 1
        elif token.string in {')', ']', '}'}:
            parenlev -= 1
            if parenlev < 0: return True
    return False


def find_last_indent(lines: list[str]) -> int:
    m = _indent_re.match(lines[-1])
    return len(m.group(0).replace('\t', ' ' * 4)) if m else 0


def compile_command(source, filename='<input>', symbol='single'):
    'Compile `source` with a fresh top-level-await compiler so __future__ flags never leak across queries.'
    cc = codeop.CommandCompiler()
    cc.compiler.flags |= ast.PyCF_ALLOW_TOP_LEVEL_AWAIT
    return cc(source, filename, symbol)


# Arbitrary limit to prevent getting stuck in infinite loops
TRANSFORM_LOOP_LIMIT = 500


class TransformerManager:
    'Apply line and token transformations to a cell.'

    def __init__(self):
        self.cleanup_transforms = [leading_indent]
        self.line_transforms = [cell_magic]
        self.token_transformers = [MagicAssign, SystemAssign, EscapedCommand, HelpEnd]

    def _walk_token_transforms(self, lines, apply=None):
        for _ in range(TRANSFORM_LOOP_LIMIT):
            tokens = make_tokens_by_line(lines)
            candidates = [t for cls in self.token_transformers if (t := cls.find(tokens))]
            for t in sorted(candidates, key=TokenTransformBase.sortby):
                try: transformed = t.transform(lines)
                except SyntaxError: continue
                lines = transformed if apply is None else apply(lines, t, transformed)
                break
            else: return lines
        raise RuntimeError(f'Input transformation still changing after {TRANSFORM_LOOP_LIMIT} iterations. Aborting.')

    def do_token_transforms(self, lines): return self._walk_token_transforms(lines)

    def transform_cell(self, cell: str) -> str:
        'Transforms a cell of input code'
        if not cell.endswith("\n"): cell += "\n"
        lines = cell.splitlines(keepends=True)
        for transform in self.cleanup_transforms + self.line_transforms: lines = transform(lines)
        lines = self.do_token_transforms(lines)
        return "".join(lines)

    def _check_tokens(self, lines, ends_with_newline):
        tokens_by_line = make_tokens_by_line(lines)
        if len(lines) == 1 and tokens_by_line and has_sunken_brackets(tokens_by_line[0]): return 'invalid', None
        if not tokens_by_line or tokens_by_line[-1][-1].type not in (tokenize.ENDMARKER, tokenize.ERRORTOKEN):
            return 'incomplete', find_last_indent(lines)
        last_token_line = None
        if {t.type for t in tokens_by_line[-1]} in ({tokenize.DEDENT, tokenize.ENDMARKER}, {tokenize.ENDMARKER}) and len(tokens_by_line) > 1:
            last_token_line = tokens_by_line.pop()
        newline_types = {tokenize.NEWLINE, tokenize.COMMENT, tokenize.ENDMARKER}
        while tokens_by_line[-1] and tokens_by_line[-1][-1].type in newline_types: tokens_by_line[-1].pop()
        if not tokens_by_line[-1]: return 'incomplete', find_last_indent(lines)
        if tokens_by_line[-1][-1].string == ':':
            ix = next((i for i, t in enumerate(tokens_by_line[-1]) if t.type not in {tokenize.INDENT, tokenize.DEDENT}), 0)
            return 'incomplete', tokens_by_line[-1][ix].start[1] + 4
        try: res = compile_command(''.join(lines), symbol='exec')
        except (SyntaxError, OverflowError, ValueError, TypeError, MemoryError): return 'invalid', None
        if res is None: return 'incomplete', find_last_indent(lines)
        if last_token_line and last_token_line[0].type == tokenize.DEDENT:
            return ('complete', None) if ends_with_newline else ('incomplete', find_last_indent(lines))
        return 'complete', None

    def check_complete(self, cell: str):
        "Return `(status, indent_spaces)` where status is `'complete'`, `'incomplete'`, or `'invalid'`."
        ends_with_newline = '\n' in cell and not cell.rsplit('\n', 1)[-1].strip()
        if not ends_with_newline: cell += '\n'
        lines = cell.splitlines(keepends=True)
        if not lines: return 'complete', None
        last_nonempty = next((l for l in reversed(lines) if l.strip()), '')
        if last_nonempty.strip('\r\n').endswith('\\'): return 'incomplete', find_last_indent(lines)
        try:
            for t in self.cleanup_transforms:
                if not getattr(t, 'has_side_effects', False): lines = t(lines)
            if _cell_magic_idx(lines) is not None:
                return ('incomplete', find_last_indent(lines)) if lines[-1].strip() else ('complete', None)
            for t in self.line_transforms:
                if not getattr(t, 'has_side_effects', False): lines = t(lines)
            lines = self.do_token_transforms(lines)
        except SyntaxError: return 'invalid', None
        return self._check_tokens(lines, ends_with_newline)


def _manager() -> TransformerManager:
    global _default_manager
    if _default_manager is None: _default_manager = TransformerManager()
    return _default_manager


def transform_cell(src: str) -> str:
    'Transform notebook syntax (`%`, `%%`, `!`, `?`) into executable Python.'
    return _manager().transform_cell(src)


def check_complete(src: str) -> tuple[str, int | None]:
    "Return `(status, indent_spaces)` where status is `'complete'`, `'incomplete'`, or `'invalid'`."
    return _manager().check_complete(src)


def _mask_match(lines, t, transformed):
    end = t.start_line + len(lines) - len(transformed) + 1
    for j in range(t.start_line, end):
        col = t.start_col if j == t.start_line else 0
        lines[j] = lines[j][:col] + ('0' if j == t.start_line else '').ljust(len(lines[j]) - col - 1) + '\n'
    return lines


def mask_lines(
    lines: list[str], # Cell source lines without trailing newlines (as from `str.splitlines()`)
) -> list[str] | None:
    'Mask notebook syntax with equal-length Python placeholders preserving positions, or return None for whole-cell magics.'
    if not lines: return []
    raw = [line + '\n' for line in lines]
    if _cell_magic_idx(leading_indent(raw)) is not None: return None
    return [line[:-1] for line in _manager()._walk_token_transforms(raw, _mask_match)]
