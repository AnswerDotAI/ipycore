'IPython rich display formatting, without traitlets configuration.'
# Adapted from IPython/core/formatters.py and IPython/utils/dir2.py (BSD-3-Clause).
import inspect, traceback, types, warnings
from functools import wraps
from io import StringIO

from .pretty import RepresentationPrinter, _type_pprinters, _type_printer

__all__ = ['BaseFormatter', 'DisplayFormatter']


def _get_real_method(obj, name):
    'Ignore unbound methods on classes and proxies that claim to have every attribute.'
    try:
        if getattr(obj, '_ipython_canary_method_should_not_exist_', None) is not None: return None
        method = getattr(obj, name, None)
    except Exception: return None
    if inspect.isclass(obj) and not isinstance(method, types.MethodType): return None
    if callable(method): return method


def _catch_format_error(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        try: return f(*args, **kwargs)
        except NotImplementedError: pass  # IPython's opt-out for this representation.
        except Exception:
            from .shell import active_shell
            shell = active_shell()
            if shell is None: traceback.print_exc()
            else: shell.showtraceback()
    return wrapper


class BaseFormatter(dict):
    "Registered printers take priority over the object's own representation."
    def __init__(self, print_method=None):
        self.print_method = print_method
        if print_method is None: self.update(_type_pprinters)

    def for_type(self, typ, func=None):
        old = self.get(typ)
        if func is not None: self[typ] = func
        return old

    def for_type_by_name(self, type_module, type_name, func=None): return self.for_type((type_module, type_name), func)

    def lookup(self, obj):
        for cls in type(obj).__mro__:
            if (printer := _type_printer(self, cls)) is not None: return printer

    @_catch_format_error
    def __call__(self, obj):
        if self.print_method is None:
            stream = StringIO()
            printer = RepresentationPrinter(stream, type_pprinters=self)
            printer.pretty(obj)
            printer.flush()
            return stream.getvalue()
        if (printer := self.lookup(obj)) is not None: return printer(obj)
        if (method := _get_real_method(obj, self.print_method)) is not None: return method()


@_catch_format_error
def _ipython_display(obj):
    if (method := _get_real_method(obj, '_ipython_display_')) is not None:
        method()
        return True


@_catch_format_error
def _mimebundle(obj, include, exclude):
    method = _get_real_method(obj, '_repr_mimebundle_')
    if method is not None:
        bundle = method(include=include, exclude=exclude)
        if isinstance(bundle, dict): return bundle, {}
        if isinstance(bundle, tuple) and len(bundle) == 2 and all(isinstance(x, dict) for x in bundle): return bundle
        if bundle is not None: warnings.warn("_repr_mimebundle_ must return a dict or (data, metadata) dicts")


_methods = {'text/plain': None, 'text/html': '_repr_html_', 'text/markdown': '_repr_markdown_', 'image/svg+xml': '_repr_svg_',
    'image/png': '_repr_png_', 'image/jpeg': '_repr_jpeg_', 'text/latex': '_repr_latex_', 'application/json': '_repr_json_',
    'application/javascript': '_repr_javascript_', 'application/pdf': '_repr_pdf_'}
_return_types = {'image/png': (bytes,str), 'image/jpeg': (bytes,str), 'application/pdf': (bytes,str), 'application/json': (list,dict)}


class DisplayFormatter:
    def __init__(self):
        self.formatters = {mime: BaseFormatter(method) for mime,method in _methods.items()}
        self._metadata = {}

    def register(self, mime: str, typ, fn=None):
        'Register (or clear when `fn` is None) a formatter for `mime` keyed by type, `(module, name)`, or `module.QualName`.'
        fmt = self.formatters[mime]
        if fn is None: fmt.pop(typ, None)
        else: fmt[typ] = fn

    def register_metadata(self, typ, md_or_fn=None):
        'Register (or clear when None) per-type metadata dict or `(obj, data, meta) -> meta` hook.'
        if md_or_fn is None: self._metadata.pop(typ, None)
        else: self._metadata[typ] = md_or_fn

    def _apply_metadata(self, obj, data, meta):
        if not data or not self._metadata: return meta
        for cls in reversed(type(obj).__mro__):
            entry = _type_printer(self._metadata, cls)
            if entry is None: continue
            if callable(entry):
                if (res := entry(obj, data, meta)) is not None: meta = res
            else:
                for mime, md in entry.items():
                    if mime in data: meta[mime] = {**(meta.get(mime) or {}), **md}
        return meta

    def format(self, obj, include=None, exclude=None):
        'Format an object as a (MIME bundle, MIME-keyed metadata) pair.'
        if _ipython_display(obj): return {}, {}
        data,meta = _mimebundle(obj, include, exclude) or ({}, {})
        def wanted(mime): return (not include or mime in include) and (not exclude or mime not in exclude)
        data,meta = ({k:v for k,v in d.items() if wanted(k)} for d in (data,meta))
        for mime,formatter in self.formatters.items():
            if not wanted(mime) or (mime in data and formatter.lookup(obj) is None): continue
            value,md = formatter(obj),None
            if isinstance(value, tuple) and len(value) == 2: value,md = value
            if value is None: continue
            if not isinstance(value, _return_types.get(mime,str)):
                warnings.warn(f"{mime} formatter returned {type(value).__name__} for {type(obj).__name__}")
                continue
            data[mime] = value
            if md is not None: meta[mime] = md
        return data, self._apply_metadata(obj, data, meta)
