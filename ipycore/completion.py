'Shell-level completion and inspection combining magic/path handling with lazy jety.'
# Copyright (c) Answer.AI. Apache-2.0.

import os, re
from pathlib import Path

from jety import Completer, Completion, Inspection, Signature
from jety.live import inspect_name

from .error import UsageError
from .magics import _timeit_args
from .transform import _cell_magic_idx, leading_indent

__all__ = ['complete_shell', 'inspect_shell', 'inspect_magic']

_magic_re = re.compile(r'^\s*(?:[A-Za-z_]\w*\s*=\s*)?(%{1,2})([A-Za-z0-9_]*)\Z')
_magic_tail_re = re.compile(r'[A-Za-z0-9_]*')
_cd_re = re.compile(r'^\s*%cd\s+(?:-[a-zA-Z]+\s+)*([^\s]*)\Z')
_cmd_path_re = re.compile(r"""^\s*(?:[A-Za-z_]\w*\s*=\s*)?(!\S*|%[A-Za-z_]\w*)\s+(?:.*\s)?([^\s'"()[\]{},;]+)\Z""")
_bare_path_re = re.compile(r"""(?:^|[\s(=,;])((?:/|\.\.?/|~/)[^\s'"()[\]{},;]*)\Z""")
_path_tail_re = re.compile(r"""[^\s'"/()[\]{},;]*""")
_magic_line_re = re.compile(r'^\s*(?:[A-Za-z_]\w*\s*=\s*)?(%{1,2}[A-Za-z0-9_]*)')
_val_end_re = re.compile(r"""[\w)\]}'"]\Z""")
_str_tok_re = re.compile(r"""#.*$|'''(?:\\.|(?!''').)*'''|\"\"\"(?:\\.|(?!\"\"\").)*\"\"\"|'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|([brufBRUF]{0,2})('''|\"\"\"|'|\")(.*)\Z""")


def _magic_completions(shell, code, pos, src, line):
    if not (m := _magic_re.match(line)): return None
    prefix, part = m.groups()
    if prefix == '%%' and _cell_magic_idx(leading_indent(code.splitlines(keepends=True))) != src.count('\n'): return None
    kind = 'cell' if prefix == '%%' else 'line'
    tail = _magic_tail_re.match(code[pos:])
    end = pos + (len(tail.group(0)) if tail else 0)
    start = pos - len(prefix) - len(part)
    names = sorted(k for k in shell.magics[kind] if k.startswith(part))
    return [Completion(prefix + k, start, end, 'magic', '', rank=1) for k in names]


def _in_fstring_expr(content):
    depth, i, n = 0, 0, len(content)
    while i < n:
        if content[i:i + 2] in ('{{', '}}'): i += 2
        else:
            if content[i] == '{': depth += 1
            elif content[i] == '}' and depth: depth -= 1
            i += 1
    return depth > 0


def _open_string(line):
    'Return (before_quote, quote, content) if line ends inside an unclosed single-line string literal.'
    for m in _str_tok_re.finditer(line):
        if m.group(2) is not None:
            prefix, quote, content = m.group(1), m.group(2), m.group(3)
            if len(quote) == 3 or ('f' in prefix.lower() and _in_fstring_expr(content)): return None
            return (line[:m.start()], quote, content)
    return None


def _list_path(raw_path, cursor_pos, tail_len=0, *, dirs_only=False, quote=None, shell=False):
    dir_part, sep, name_part = raw_path.rpartition('/')
    if sep: base = Path(dir_part + '/').expanduser() if dir_part in ('', '~') else Path(dir_part).expanduser()
    else: base = Path.cwd()
    if not base.is_dir(): return []
    start = cursor_pos - len(name_part)
    end = cursor_pos + tail_len
    show_hidden = name_part.startswith('.')
    items = []
    try: entries = sorted(os.scandir(base), key=lambda e: (not e.is_dir(), e.name.lower()))
    except OSError: return []
    for entry in entries:
        if not show_hidden and entry.name.startswith('.'): continue
        if not entry.name.startswith(name_part): continue
        is_dir = entry.is_dir()
        if dirs_only and not is_dir: continue
        text = entry.name + ('/' if is_dir else '')
        if quote: text = text.replace('\\', '\\\\').replace(quote, '\\'+quote)
        elif shell and os.name == 'posix': text = re.sub(r'([^\w@%+=:,./-])', r'\\\1', text)
        items.append(Completion(text, start, end, 'folder' if is_dir else 'path', '', rank=2))
    return items


def _bare_path_completions(line, m, cursor_pos, tail_len):
    raw = m.group(1)
    if raw.startswith(('./', '../', '~/')): return _list_path(raw, cursor_pos, tail_len)
    before = line[:m.start(1)].rstrip()
    is_cmd = line.lstrip().startswith(('!', '%'))
    if raw.count('/') == 1 and not is_cmd and _val_end_re.search(before): return None
    return _list_path(raw, cursor_pos, tail_len) or None


def _path_completions(code, cursor_pos, line, in_str):
    tail = _path_tail_re.match(code[cursor_pos:])
    tail_len = len(tail.group(0)) if tail else 0
    if m := _cd_re.match(line): return _list_path(m.group(1), cursor_pos, tail_len, dirs_only=True)
    if in_str is not None:
        before, quote, content = in_str
        if not content or before.rstrip().endswith('['): return None
        items = _list_path(content, cursor_pos, tail_len, quote=quote)
        return items if '/' in content else items or None
    if m := _cmd_path_re.match(line):
        cmd, path = m.groups()
        if cmd.startswith('!') or cmd == '%run' or '/' in path: return _list_path(path, cursor_pos, tail_len, shell=True)
    if m := _bare_path_re.search(line): return _bare_path_completions(line, m, cursor_pos, tail_len)
    return None


def _completer(shell):
    if shell._completer is None: shell._completer = Completer(shell.ns)
    return shell._completer


def complete_shell(
    shell, # Active Shell
    code: str, # Full cell text
    cursor_pos: int | None = None, # Character offset in code (defaults to end)
    *,
    async_: bool = False, # Return an awaitable for static ty queries?
):
    'Complete magics, filesystem paths, or Python expressions via lazy jety.'
    pos = len(code) if cursor_pos is None else cursor_pos
    src = code[:pos]
    line = src.rsplit('\n', 1)[-1]
    in_str = _open_string(line)
    if in_str is None and (res := _magic_completions(shell, code, pos, src, line)) is not None: return res
    if (m := _magic_line_re.match(line)) and m[1] == '%timeit':
        try: _, stmt = _timeit_args(line[m.end():])
        except UsageError: return []
        if not stmt: return []
        # Keep Jety's replacement offsets relative to the whole cell.
        code = src[:pos-len(line)] + stmt.rjust(len(line)) + code[pos:]
        line = stmt
    if (res := _path_completions(code, pos, line, in_str)) is not None: return res
    c = _completer(shell)
    return c.acomplete(code, pos) if async_ else c.complete(code, pos)


def _magic_token_at(code, pos):
    line_start = code.rfind('\n', 0, pos) + 1
    line_end = code.find('\n', pos)
    if line_end < 0: line_end = len(code)
    line = code[line_start:line_end]
    col = pos - line_start
    m = _magic_line_re.match(line)
    if m and m.start(1) <= col <= m.end(1): return m.group(1)
    return None


def inspect_magic(shell, name, detail_level=0):
    'Inspect a registered line or cell magic using jety live introspection.'
    raw = name.strip()
    if raw.startswith('%%'): prefix, bare, fn = '%%', raw[2:], shell.magics['cell'].get(raw[2:])
    elif raw.startswith('%'): prefix, bare, fn = '%', raw[1:], shell.magics['line'].get(raw[1:])
    else: prefix, bare, fn = '', raw, shell.magics['line'].get(raw) or shell.magics['cell'].get(raw)
    if fn is None or not bare: return None
    info = inspect_name({bare: fn}, bare, detail_level=detail_level)
    if info is None or not prefix: return info
    sigs = tuple(Signature(prefix + s.label, s.parameters, s.documentation) for s in info.signatures)
    text = info.text if detail_level else ''
    return Inspection(text, sigs, info.active_parameter, info.active_signature) if sigs else Inspection(prefix + info.text)


def inspect_shell(
    shell, # Active Shell
    code: str, # Full cell text
    cursor_pos: int | None = None, # Character offset in code (defaults to end)
    detail_level: int = 0, # Use 1 to include source code
    *,
    async_: bool = False, # Return an awaitable for static ty queries?
):
    'Inspect magics or Python expressions via lazy jety.'
    pos = len(code) if cursor_pos is None else cursor_pos
    if (tok := _magic_token_at(code, pos)) is not None: return inspect_magic(shell, tok, detail_level) or Inspection()
    c = _completer(shell)
    return c.ainspect(code, pos, detail_level) if async_ else c.inspect(code, pos, detail_level)
