'Extension loading and lifecycle management compatible with IPython.core.extensions.'
# Copyright (c) IPython Development Team. BSD-3-Clause.

import sys
from importlib import import_module, reload

__all__ = ['ExtensionManager']

_BUILTIN_EXTS = {'autoreload': 'ipycore.autoreload'}


class ExtensionManager:
    'Load, unload, and reload extensions defining load_ipython_extension(ip).'
    def __init__(self, shell=None):
        self.shell = shell
        self.loaded = set()
        self._aliases = {'IPython.extensions.autoreload': 'ipycore.autoreload'}

    def _resolve(self, module_str): return self._aliases.get(module_str, module_str)

    def load_extension(self, module_str: str):
        'Load an extension by module name; returns "already loaded", "no load function", or None.'
        resolved = self._resolve(module_str)
        try: return self._load_extension(resolved)
        except ModuleNotFoundError as e:
            if module_str in _BUILTIN_EXTS and e.name in (resolved, module_str):
                target = _BUILTIN_EXTS[module_str]
                self._aliases[module_str] = target
                return self._load_extension(target)
            raise

    def _load_extension(self, module_str: str):
        if module_str in self.loaded: return 'already loaded'
        with self.shell.builtin_trap():
            mod = sys.modules[module_str] if module_str in sys.modules else import_module(module_str)
            if not self._call_load(mod): return 'no load function'
            self.loaded.add(module_str)

    def unload_extension(self, module_str: str):
        'Unload an extension via unload_ipython_extension(ip); returns "not loaded", "no unload function", or None.'
        resolved = self._resolve(module_str)
        if resolved not in self.loaded: return 'not loaded'
        if resolved in sys.modules:
            with self.shell.builtin_trap():
                if not self._call_unload(sys.modules[resolved]): return 'no unload function'
                self.loaded.discard(resolved)

    def reload_extension(self, module_str: str):
        'Unload (if possible), importlib.reload, and re-load an extension.'
        resolved = self._resolve(module_str)
        if resolved in self.loaded and resolved in sys.modules:
            self.unload_extension(resolved)
            with self.shell.builtin_trap():
                mod = reload(sys.modules[resolved])
                if self._call_load(mod): self.loaded.add(resolved)
        else: self.load_extension(module_str)

    def _call_load(self, mod):
        if hasattr(mod, 'load_ipython_extension'):
            mod.load_ipython_extension(self.shell)
            return True

    def _call_unload(self, mod):
        if hasattr(mod, 'unload_ipython_extension'):
            mod.unload_ipython_extension(self.shell)
            return True
