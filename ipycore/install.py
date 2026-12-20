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


def _pkg(name, search_locations=None):
    mod = ModuleType(name)
    mod.__package__ = name
    mod.__path__ = list(search_locations) if search_locations is not None else []
    spec = ModuleSpec(name, loader=None, is_package=True)
    spec.submodule_search_locations = mod.__path__
    mod.__spec__ = spec
    mod._ipycore = True
    return mod


def _mod(name, **attrs):
    mod = ModuleType(name)
    mod.__package__ = name.rpartition('.')[0]
    mod.__spec__ = ModuleSpec(name, loader=None, is_package=False)
    mod._ipycore = True
    for k,v in attrs.items(): setattr(mod, k, v)
    return mod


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

    comp_mod = importlib.import_module('ipycore.compat')
    disp_mod = importlib.import_module('ipycore.display')
    err_mod = importlib.import_module('ipycore.error')
    ext_mod = importlib.import_module('ipycore.extensions')
    fmt_mod = importlib.import_module('ipycore.formatters')
    magic_mod = importlib.import_module('ipycore.magic')
    margs_mod = importlib.import_module('ipycore.magic_arguments')
    page_mod = importlib.import_module('ipycore.page')
    shell_mod = importlib.import_module('ipycore.shell')
    trans_mod = importlib.import_module('ipycore.transform')
    ipy_ext_pkg = importlib.import_module('ipycore._ipy_ext')

    ip = _pkg('IPython')
    ip.version_info = VERSION_INFO
    ip.__version__ = VERSION
    ip.get_ipython = shell_mod.active_shell
    ip.display = disp_mod

    core = _pkg('IPython.core')
    getipython_mod = _mod('IPython.core.getipython', get_ipython=shell_mod.active_shell, __all__=['get_ipython'])
    is_mod = _mod('IPython.core.interactiveshell', InteractiveShell=shell_mod.Shell, ExecutionInfo=comp_mod.ExecutionInfo,
        ExecutionResult=shell_mod.RunResult, get_ipython=shell_mod.active_shell,
        __all__=['ExecutionInfo', 'ExecutionResult', 'InteractiveShell', 'get_ipython'])
    core_mods = dict(getipython=getipython_mod, interactiveshell=is_mod, inputtransformer2=trans_mod, display=disp_mod,
        error=err_mod, extensions=ext_mod, formatters=fmt_mod, magic=magic_mod, magic_arguments=margs_mod, page=page_mod)
    for k,v in core_mods.items(): setattr(core, k, v)
    ip.core = core

    exts = _pkg('IPython.extensions', ipy_ext_pkg.__path__)
    ip.extensions = exts

    utils = _pkg('IPython.utils')
    cap_names = ['capture_output', 'CapturedIO', 'RichOutput']
    capture_mod = _mod('IPython.utils.capture', __all__=cap_names, **{k: getattr(disp_mod, k) for k in cap_names})
    utils.capture = capture_mod
    ip.utils = utils

    sys.modules.update({'IPython': ip, 'IPython.display': disp_mod, 'IPython.core': core, 'IPython.extensions': exts,
        'IPython.utils': utils, 'IPython.utils.capture': capture_mod})
    sys.modules.update({f'IPython.core.{k}': v for k,v in core_mods.items()})
    _install_matplotlib_inline()
    return ip
