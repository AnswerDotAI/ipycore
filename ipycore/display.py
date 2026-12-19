'Display objects, rich display helpers, and semicolon detection.'
# Adapted from IPython/core/{display,display_functions}.py, Copyright the IPython Development Team (BSD-3-Clause).
import gzip, html as html_mod, json, tokenize, warnings
from base64 import b64encode
from copy import deepcopy
from io import StringIO
from pathlib import PurePath
from secrets import token_hex
from struct import unpack_from

from fastcore.meta import delegates
from fastcore.xtras import detect_mime, truncstr

from .io import CapturedIO, RichOutput, active_display_sink, capture_output

__all__ = ['display', 'DisplayHandle', 'update_display', 'clear_output', 'DisplayObject', 'TextDisplayObject',
           'Pretty', 'HTML', 'Markdown', 'Latex', 'Math', 'SVG', 'Javascript', 'JSON', 'Image',
           'display_pretty', 'display_html', 'display_markdown', 'display_svg', 'display_png',
           'display_jpeg', 'display_webp', 'display_latex', 'display_json', 'display_javascript', 'display_pdf',
           'semicolon_at_end_of_expression', 'RichOutput', 'CapturedIO', 'capture_output']


class DisplayObject:
    'Wrap literal display data, with explicit filename= and url= loading via reload().'
    _read_flags = 'r'

    def __init__(self, data=None, url=None, filename=None, metadata=None):
        self.url,self.filename = url,filename
        self.metadata = {} if metadata is None else metadata
        self.data = data
        self.reload()
        self._check_data()

    def _check_data(self): pass

    def reload(self):
        'Reload raw data from filename or url when explicitly supplied.'
        if self.filename is not None:
            enc = None if 'b' in self._read_flags else 'utf-8'
            with open(self.filename, self._read_flags, encoding=enc) as f: self.data = f.read()
        elif self.url is not None:
            from urllib.request import urlopen
            with urlopen(self.url) as resp:
                raw = resp.read()
                enc = None
                for part in resp.headers.get('content-type', '').split(';'):
                    if part.strip().lower().startswith('charset='):
                        enc = part.strip().split('=', 1)[1].strip()
                        break
                if 'gzip' in resp.headers.get('content-encoding', '').lower(): raw = gzip.decompress(raw)
            if 'b' in self._read_flags: self.data = raw
            else: self.data = raw.decode(enc or 'utf-8', 'replace')

    def __repr__(self):
        s = self.data if self.data is not None else self.url or self.filename
        if s is None: return f'<{type(self).__module__}.{type(self).__name__} object>'
        return f'{type(self).__name__}({s if isinstance(s, str) else truncstr(str(s), 30)})'

    def _data_and_metadata(self): return (self.data, deepcopy(self.metadata)) if self.metadata else self.data


class TextDisplayObject(DisplayObject):
    def __init__(self, data=None, url=None, filename=None, metadata=None):
        if isinstance(data, PurePath): data = str(data)
        super().__init__(data=data, url=url, filename=filename, metadata=metadata)

    def _check_data(self):
        if self.data is not None and not isinstance(self.data, str):
            raise TypeError(f"{type(self).__name__} expects text, not {type(self.data).__name__}")


class Pretty(TextDisplayObject):
    def _repr_pretty_(self, pp, cycle): return pp.text(self.data)


class HTML(TextDisplayObject):
    _repr_html_ = DisplayObject._data_and_metadata
    def __html__(self): return self.data

class Markdown(TextDisplayObject): _repr_markdown_ = DisplayObject._data_and_metadata
class Latex(TextDisplayObject): _repr_latex_ = DisplayObject._data_and_metadata
class Javascript(TextDisplayObject): _repr_javascript_ = DisplayObject._data_and_metadata


class Math(TextDisplayObject):
    def _repr_latex_(self):
        s = r'$\displaystyle %s$' % self.data.strip('$')
        return (s, deepcopy(self.metadata)) if self.metadata else s


class JSON(DisplayObject):
    def __init__(self, data=None, url=None, filename=None, expanded=False, metadata=None, root='root', **kwargs):
        md = {'expanded':expanded, 'root':root, **(metadata or {}), **kwargs}
        super().__init__(data=data, url=url, filename=filename, metadata=md)

    def _check_data(self):
        if self.data is not None and not isinstance(self.data, (dict, list)):
            raise TypeError(f"{type(self).__name__} expects JSONable dict or list, not {self.data!r}")

    @property
    def data(self): return self._data

    @data.setter
    def data(self, data):
        if isinstance(data, str):
            if self.filename is None and self.url is None: warnings.warn("JSON expects JSONable dict or list, not JSON strings")
            data = json.loads(data)
        self._data = data

    def _repr_json_(self): return self.data, deepcopy(self.metadata)


class SVG(DisplayObject):
    _repr_svg_ = DisplayObject._data_and_metadata

    @property
    def data(self): return self._data

    @data.setter
    def data(self, svg):
        if svg is not None:
            from xml.dom import minidom
            nodes = minidom.parseString(svg).getElementsByTagName('svg')
            if nodes: svg = nodes[0].toxml()
            elif isinstance(svg, bytes): svg = svg.decode(errors='replace')
        self._data = svg


class Image(DisplayObject):
    'Display encoded image bytes, or load from explicit filename= or url=.'
    _read_flags = 'rb'

    def __init__(self, data=None, url=None, filename=None, format=None, embed=None,
        width=None, height=None, retina=False, unconfined=False, metadata=None, alt=None):
        self.format = format.lower() if format else None
        self.embed = (url is None) if embed is None else embed
        self.retina,self.unconfined = retina,unconfined
        super().__init__(data=data, url=url, filename=filename, metadata=metadata)
        for name,value in dict(width=width, height=height, alt=alt).items():
            setattr(self, name, value if value is not None else self.metadata.get(name) or None)
        if self.retina and self.embed: self._apply_retina()

    def _apply_retina(self):
        if isinstance(self.data, bytes) and self.data.startswith(b'\x89PNG\r\n\x1a\n'):
            w,h = unpack_from('>II', self.data, self.data.index(b'IHDR') + 4)
            self.width,self.height = w // 2, h // 2

    def reload(self):
        if self.embed:
            super().reload()
            if self.retina: self._apply_retina()

    def _repr_html_(self):
        if self.embed: return None
        parts = [f'src="{html_mod.escape(self.url or "")}"']
        if self.width: parts.append(f'width="{int(self.width)}"')
        if self.height: parts.append(f'height="{int(self.height)}"')
        if self.unconfined: parts.append('class="unconfined"')
        if self.alt: parts.append(f'alt="{html_mod.escape(self.alt)}"')
        return f'<img {" ".join(parts)}/>'

    def _repr_mimebundle_(self, include=None, exclude=None):
        if not self.embed: return {'text/html': self._repr_html_()}, {}
        mime = detect_mime(self.data) if isinstance(self.data, bytes) else None
        if not mime and self.format: mime = f'image/{"jpeg" if self.format == "jpg" else self.format}'
        if not mime or not mime.startswith('image/'): raise ValueError("Expected image bytes")
        md = self.metadata.copy()
        if self.width: md['width'] = self.width
        if self.height: md['height'] = self.height
        if self.unconfined: md['unconfined'] = self.unconfined
        if self.alt: md['alt'] = self.alt
        return {mime:b64encode(self.data).decode('ascii')}, ({mime:md} if md else {})


def _merge(d1, d2):
    'Like update, but merge nested metadata dictionaries.'
    if not isinstance(d2, dict) or not isinstance(d1, dict): return d2
    for key,value in d2.items(): d1[key] = _merge(d1.get(key), value)
    return d1


def _get_shell():
    from .interactiveshell import get_ipython
    return get_ipython()


class DisplayHandle:
    'Publish or update displays sharing an ID.'
    def __init__(self, display_id=None): self.display_id = token_hex(16) if display_id is None else display_id
    def __repr__(self): return f'<{type(self).__name__} display_id={self.display_id}>'
    def display(self, obj, **kwargs): display(obj, display_id=self.display_id, **kwargs)
    def update(self, obj, **kwargs): update_display(obj, display_id=self.display_id, **kwargs)


def _format_display_obj(shell, obj, *, raw, include, exclude, metadata):
    if raw: return obj, metadata or {}
    with shell.user_code(): data, md = shell.display_formatter.format(obj, include=include, exclude=exclude)
    if not data: return None, None
    return data, (_merge(deepcopy(md), metadata) if metadata else md)


def display(
    *objs, # Objects or raw MIME bundles to publish
    include=None, # Optional collection of MIME types to include
    exclude=None, # Optional collection of MIME types to exclude
    metadata: dict | None = None, # Optional MIME-keyed metadata merged into formatted output
    transient: dict | None = None, # Optional transient metadata such as display_id
    display_id: str | bool | None = None, # True to allocate a display ID, or an explicit ID string
    raw: bool = False, # True when objs are already raw MIME bundles
    clear: bool = False, # Clear existing cell output before publishing?
    update: bool = False, # Publish as an update_display_data event?
):
    'Publish objects or raw MIME bundles. Return a handle if a display ID is requested.'
    shell = _get_shell()
    if shell is None:
        if not raw: return print(*objs)
        for obj in objs: active_display_sink().display(obj, metadata or {}, transient, update=update)
        return
    transient = {} if transient is None else dict(transient)
    if display_id:
        handle = DisplayHandle(None if display_id is True else display_id)
        transient['display_id'] = handle.display_id
    if update and 'display_id' not in transient: raise TypeError('display_id required for update_display')
    if not objs and display_id: objs,raw = [{}],True
    if clear: clear_output(wait=True)

    for obj in objs:
        data, md = _format_display_obj(shell, obj, raw=raw, include=include, exclude=exclude, metadata=metadata)
        if data is not None: shell.display_pub.publish(data, md, transient=transient, update=update)
    if display_id: return handle


def _display_mimetype(mimetype, objs, raw=False, metadata=None):
    if metadata: metadata = {mimetype:metadata}
    if raw: objs = [{mimetype:obj} for obj in objs]
    display(*objs, raw=raw, metadata=metadata, include=[mimetype])

@delegates(_display_mimetype, but=['mimetype', 'objs'])
def display_pretty(*objs, **kwargs): _display_mimetype('text/plain', objs, **kwargs)
@delegates(_display_mimetype, but=['mimetype', 'objs'])
def display_html(*objs, **kwargs): _display_mimetype('text/html', objs, **kwargs)
@delegates(_display_mimetype, but=['mimetype', 'objs'])
def display_markdown(*objs, **kwargs): _display_mimetype('text/markdown', objs, **kwargs)
@delegates(_display_mimetype, but=['mimetype', 'objs'])
def display_svg(*objs, **kwargs): _display_mimetype('image/svg+xml', objs, **kwargs)
@delegates(_display_mimetype, but=['mimetype', 'objs'])
def display_png(*objs, **kwargs): _display_mimetype('image/png', objs, **kwargs)
@delegates(_display_mimetype, but=['mimetype', 'objs'])
def display_jpeg(*objs, **kwargs): _display_mimetype('image/jpeg', objs, **kwargs)
@delegates(_display_mimetype, but=['mimetype', 'objs'])
def display_webp(*objs, **kwargs): _display_mimetype('image/webp', objs, **kwargs)
@delegates(_display_mimetype, but=['mimetype', 'objs'])
def display_latex(*objs, **kwargs): _display_mimetype('text/latex', objs, **kwargs)
@delegates(_display_mimetype, but=['mimetype', 'objs'])
def display_json(*objs, **kwargs): _display_mimetype('application/json', objs, **kwargs)
@delegates(_display_mimetype, but=['mimetype', 'objs'])
def display_javascript(*objs, **kwargs): _display_mimetype('application/javascript', objs, **kwargs)
@delegates(_display_mimetype, but=['mimetype', 'objs'])
def display_pdf(*objs, **kwargs): _display_mimetype('application/pdf', objs, **kwargs)


@delegates(display, but=['objs', 'display_id', 'update'])
def update_display(obj, *, display_id, **kwargs):
    'Publish an update to an existing display ID.'
    kwargs['update'] = True
    display(obj, display_id=display_id, **kwargs)


def clear_output(wait=False):
    'Clear cell output via the active shell or IOSink.'
    shell = _get_shell()
    if shell is not None: shell.display_pub.clear_output(wait)
    else: active_display_sink().clear(wait)


def semicolon_at_end_of_expression(expression: str) -> bool:
    'Return True when the last non-comment token of expression is a trailing semicolon.'
    try: tokens = list(tokenize.generate_tokens(StringIO(expression).readline))
    except (tokenize.TokenError, IndentationError): return False
    for typ, text, *_ in reversed(tokens):
        if typ not in (tokenize.ENDMARKER, tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT): return typ == tokenize.OP and text == ';'
    return False


class _DisplayPubFacade:
    'Compatibility facade for shell.display_pub forwarding to the active IOSink.'

    def publish(self, data, metadata=None, *, transient=None, update=False, **kwargs):
        active_display_sink().display(data, metadata, transient, update=update, buffers=kwargs.get('buffers'))

    def clear_output(self, wait=False): active_display_sink().clear(wait)
