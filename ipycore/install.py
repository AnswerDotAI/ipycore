'Explicit installation of ipycore as the process IPython subset without importing Matplotlib or traitlets.'
# Copyright (c) Answer.AI. Apache-2.0.

import importlib, sys
from importlib.machinery import ModuleSpec, PathFinder
from types import ModuleType

__all__ = ['install', 'inline_backend_url']

VERSION_INFO = (8, 24, 0)
VERSION = '8.24.0'


def inline_backend_url() -> str:
    'Return the inline Matplotlib backend URL without importing Matplotlib.'
    if (getattr(sys.modules.get('IPython'), '_ipycore', False)
        and getattr(sys.modules.get('matplotlib_inline'), '_ipycore', False)
        and PathFinder.find_spec('matplotlib_inline') is not None
        and PathFinder.find_spec('IPython') is not None):
        return 'module://matplotlib_inline.backend_inline'
    return 'module://ipycore.inline'


def _mod(name, **attrs):
    mod = ModuleType(name)
    mod.__package__ = name.rpartition('.')[0]
    mod.__spec__ = ModuleSpec(name, loader=None)
    mod._ipycore = True
    mod.__dict__.update(attrs)
    return mod


def _pkg(name, search_locations=()):
    mod = _mod(name, __path__=list(search_locations))
    mod.__package__ = name
    mod.__spec__.submodule_search_locations = mod.__path__
    return mod


def _children(package, **modules):
    package.__dict__.update(modules)
    sys.modules.update({f'{package.__name__}.{name}':mod for name,mod in modules.items()})


def _install_matplotlib_inline():
    if 'matplotlib_inline' in sys.modules: return
    from . import _mpl_inline
    sys.modules['matplotlib_inline'] = _pkg('matplotlib_inline', _mpl_inline.__path__)


def install():
    """Register ipycore's curated IPython subset in sys.modules with no fallback to disk IPython.

    Idempotent when ipycore is already installed; raises RuntimeError if real IPython is already imported."""
    existing = sys.modules.get('IPython')
    if existing is not None:
        if getattr(existing, '_ipycore', False):
            _install_matplotlib_inline()
            return existing
        raise RuntimeError('Real IPython is already imported in this process; start a fresh process to use ipycore.')

    from . import _ipy_ext, transform
    from .compat import ExecutionInfo
    from .shell import RunResult, Shell, active_shell

    names = 'display error extensions formatters magic magic_arguments page'.split()
    modules = {name:importlib.import_module('ipycore.' + name) for name in names}
    display = modules['display']
    modules['inputtransformer2'] = transform
    modules['getipython'] = _mod('IPython.core.getipython', get_ipython=active_shell, __all__=['get_ipython'])
    modules['interactiveshell'] = _mod('IPython.core.interactiveshell', InteractiveShell=Shell, ExecutionInfo=ExecutionInfo,
        ExecutionResult=RunResult, get_ipython=active_shell, __all__=['ExecutionInfo','ExecutionResult','InteractiveShell','get_ipython'])
    cap_names = ['capture_output', 'CapturedIO', 'RichOutput']
    capture = _mod('IPython.utils.capture', __all__=cap_names, **{k:getattr(display, k) for k in cap_names})

    ip = _pkg('IPython')
    ip.version_info,ip.__version__,ip.get_ipython = VERSION_INFO,VERSION,active_shell
    sys.modules['IPython'] = ip
    _children(ip, core=_pkg('IPython.core'), display=display, utils=_pkg('IPython.utils'), extensions=_pkg('IPython.extensions', _ipy_ext.__path__))
    _children(ip.core, **modules)
    _children(ip.utils, capture=capture)
    _install_matplotlib_inline()
    return ip
