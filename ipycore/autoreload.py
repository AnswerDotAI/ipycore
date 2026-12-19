'Extension to reload modified Python modules automatically before executing cells.'
# Copyright (C) 2000 Thomas Heller
# Copyright (C) 2008 Pauli Virtanen <pav@iki.fi>
# Copyright (C) 2012 The IPython Development Team. BSD-3-Clause.

import ast, gc, logging, os, sys, traceback, types, weakref
from importlib import import_module, reload
from importlib.util import source_from_cache

from . import magic_arguments
from .magic import Magics, line_magic, magics_class

__all__ = ['AutoreloadMagics', 'ImportFromTracker', 'ModuleReloader', 'superreload',
           'load_ipython_extension', 'unload_ipython_extension']

func_attrs = '__code__ __defaults__ __doc__ __closure__ __globals__ __dict__ __kwdefaults__ __annotations__ __type_params__'.split()
mod_attrs = '__name__ __doc__ __package__ __loader__ __spec__ __file__ __cached__ __builtins__'.split()


def update_function(old, new):
    'Upgrade the code object and metadata of a function in place.'
    for name in func_attrs:
        try: setattr(old, name, getattr(new, name))
        except (AttributeError, TypeError): pass


def update_instances(old, new):
    'Point existing instances of old at the newly loaded class definition.'
    for ref in gc.get_referrers(old):
        if type(ref) is old: object.__setattr__(ref, '__class__', new)


def _objs_equal(old_obj, new_obj):
    try: return (old_obj == new_obj) is True
    except (ValueError, TypeError): return False


def update_class(old, new):
    'Update attributes, methods, properties, and live instances of old from new.'
    old_keys = list(old.__dict__)
    for key in old_keys:
        old_obj = getattr(old, key)
        try: new_obj = getattr(new, key)
        except AttributeError:
            try: delattr(old, key)
            except (AttributeError, TypeError): pass
            continue
        if _objs_equal(old_obj, new_obj): continue
        if update_generic(old_obj, new_obj): continue
        try: setattr(old, key, new_obj)
        except (AttributeError, TypeError): pass

    for key in list(new.__dict__):
        if key not in old.__dict__:
            try: setattr(old, key, getattr(new, key))
            except (AttributeError, TypeError): pass
    update_instances(old, new)


def update_property(old, new):
    'Upgrade fdel, fget, and fset functions of a property.'
    update_generic(old.fdel, new.fdel)
    update_generic(old.fget, new.fget)
    update_generic(old.fset, new.fset)


UPDATE_RULES = [(type, update_class), (types.FunctionType, update_function),
    (property, update_property), (types.MethodType, lambda a, b: update_function(a.__func__, b.__func__))]


def update_generic(a, b):
    for typ, update in UPDATE_RULES:
        if isinstance(a, typ) and isinstance(b, typ):
            update(a, b)
            return True
    return False


class ImportFromTracker:
    'Track from-imports across cells so %autoreload 3 binds newly added or updated symbols accurately.'
    def __init__(self, imports_froms: dict, symbol_map: dict):
        self.imports_froms = imports_froms
        self.symbol_map = {}
        for mod_name, mappings in (symbol_map or {}).items():
            self.symbol_map[mod_name] = {orig: (res[:] if isinstance(res, list) else [res]) for orig, res in mappings.items()}

    def add_import(self, module_name: str, original_name: str, resolved_name: str) -> None:
        'Record a successful from-import, superseding any conflicting alias for resolved_name.'
        froms = self.imports_froms.setdefault(module_name, [])
        smap = self.symbol_map.setdefault(module_name, {})
        for orig_name, res_names in list(smap.items()):
            if resolved_name in res_names and orig_name != original_name:
                res_names.remove(resolved_name)
                if not res_names:
                    if orig_name in froms: froms.remove(orig_name)
                    del smap[orig_name]
        if original_name not in froms: froms.append(original_name)
        targets = smap.setdefault(original_name, [])
        if resolved_name not in targets: targets.append(resolved_name)


def append_obj(module, d, name, obj, autoload=False):
    in_module = hasattr(obj, '__module__') and obj.__module__ == module.__name__
    if autoload:
        if not in_module and name in mod_attrs: return False
    elif not in_module: return False
    try: d.setdefault((module.__name__, name), []).append(weakref.ref(obj))
    except TypeError: pass
    return True


def _autoload_new_symbol(module, old_objects, shell, import_from_tracker, name, new_obj):
    imports_froms = import_from_tracker.imports_froms if import_from_tracker else None
    symbol_map = import_from_tracker.symbol_map if import_from_tracker else None
    if shell is None or name == 'Enum' or not append_obj(module, old_objects, name, new_obj, True): return
    if imports_froms and module.__name__ in imports_froms:
        allowed = imports_froms[module.__name__]
        if '*' not in allowed and name not in allowed: return
    resolved = symbol_map.get(module.__name__, {}).get(name) if symbol_map else None
    if resolved:
        for alias in resolved: shell.user_ns[alias] = new_obj
    else: shell.user_ns[name] = new_obj


def superreload(module, reload=reload, old_objects=None, shell=None, import_from_tracker=None):
    'Reload module and upgrade previously imported functions, methods, classes, and instances in place.'
    if old_objects is None: old_objects = {}
    for name, obj in list(module.__dict__.items()): append_obj(module, old_objects, name, obj)

    old_dict = None
    try:
        old_dict = module.__dict__.copy()
        old_name, old_loader = module.__name__, old_dict['__loader__']
        module.__dict__.clear()
        module.__dict__['__name__'] = old_name
        module.__dict__['__loader__'] = old_loader
    except (TypeError, AttributeError, KeyError): pass

    try: module = reload(module)
    except Exception:
        if old_dict is not None: module.__dict__.update(old_dict)
        raise

    for name, new_obj in list(module.__dict__.items()):
        key = (module.__name__, name)
        if key not in old_objects:
            _autoload_new_symbol(module, old_objects, shell, import_from_tracker, name, new_obj)
            if key not in old_objects: continue
        new_refs = []
        for old_ref in old_objects[key]:
            if (old_obj := old_ref()) is None: continue
            new_refs.append(old_ref)
            update_generic(old_obj, new_obj)
        if new_refs: old_objects[key] = new_refs
        else: del old_objects[key]
    return module


class ModuleReloader:
    'Track module file mtimes and reload changed modules via superreload.'
    enabled = False
    check_all = True
    autoload_obj = False

    def __init__(self, shell=None):
        self.failed, self.modules, self.skip_modules = {}, {}, {}
        self.old_objects, self.modules_mtimes = {}, {}
        self.shell = shell
        self._report = lambda msg: None
        self.import_from_tracker = ImportFromTracker({}, {})
        self.hide_errors = False
        self.check(check_all=True, do_reload=False)

    def mark_module_skipped(self, module_name):
        self.modules.pop(module_name, None)
        self.skip_modules[module_name] = True

    def mark_module_reloadable(self, module_name):
        self.skip_modules.pop(module_name, None)
        self.modules[module_name] = True

    def clear_import_tracker(self): self.import_from_tracker = ImportFromTracker({}, {})

    def aimport_module(self, module_name):
        self.mark_module_reloadable(module_name)
        import_module(module_name)
        top_name = module_name.split('.')[0]
        return sys.modules[top_name], top_name

    def filename_and_mtime(self, module):
        filename = getattr(module, '__file__', None)
        if filename is None or getattr(module, '__name__', None) in (None, '__mp_main__', '__main__'): return None, None
        _, ext = os.path.splitext(filename)
        if ext.lower() == '.py': py_filename = filename
        else:
            try: py_filename = source_from_cache(filename)
            except ValueError: return None, None
        try: return py_filename, os.stat(py_filename).st_mtime
        except OSError: return None, None

    def _reload_one(self, modname, mod, py_filename, pymtime, tracker):
        self._report(f"Reloading '{modname}'.")
        try:
            if self.autoload_obj: superreload(mod, reload, self.old_objects, self.shell, import_from_tracker=tracker)
            else: superreload(mod, reload, self.old_objects)
            self.failed.pop(py_filename, None)
        except Exception:
            if not self.hide_errors:
                logging.getLogger('autoreload').exception(f"Failed to reload module '{modname}' from file '{py_filename}'")
                print(f'[autoreload of {modname} failed: {traceback.format_exc(10)}]', file=sys.stderr)
            self.failed[py_filename] = pymtime

    def check(self, check_all=False, do_reload=True, execution_info=None):
        'Check tracked modules for newer mtimes and reload them.'
        if not self.enabled and not check_all: return
        modules = list(sys.modules) if (check_all or self.check_all) else list(self.modules)
        tracker = self.import_from_tracker if self.import_from_tracker.imports_froms else None
        for modname in modules:
            if modname in self.skip_modules: continue
            m = sys.modules.get(modname)
            py_filename, pymtime = self.filename_and_mtime(m)
            if py_filename is None: continue
            prev = self.modules_mtimes.get(modname)
            if prev is None:
                self.modules_mtimes[modname] = pymtime
                continue
            if pymtime <= prev or self.failed.get(py_filename) == pymtime: continue
            self.modules_mtimes[modname] = pymtime
            if do_reload: self._reload_one(modname, m, py_filename, pymtime, tracker)


_MODE_ALIASES = dict(off='0', explicit='1', all='2', complete='3')
_MODES = {'0': (False, None, None), '1': (True, False, False), '2': (True, True, False), '3': (True, True, True)}


@magics_class
class AutoreloadMagics(Magics):
    'Line magics %autoreload and %aimport for automatic module reloading.'
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._reloader = ModuleReloader(self.shell)
        self._reloader.check_all = False
        self._reloader.autoload_obj = False
        self.loaded_modules = set(sys.modules)

    @line_magic
    @magic_arguments.magic_arguments()
    @magic_arguments.argument('mode', type=str, default='now', nargs='?',
        help="Mode: ''/'now', '0'/'off', '1'/'explicit', '2'/'all', or '3'/'complete'.")
    @magic_arguments.argument('-p', '--print', action='store_true', default=False,
        help='Print autoreload activity to stdout.')
    @magic_arguments.argument('-l', '--log', action='store_true', default=False,
        help='Log autoreload activity at INFO level.')
    @magic_arguments.argument('--hide-errors', action='store_true', default=False,
        help='Hide autoreload errors.')
    @magic_arguments.argument('--full', action='store_true', default=False,
        help='Accepted for compatibility; ipycore always uses full superreload.')
    def autoreload(self, line=''):
        'Reload modified Python modules automatically before executing cells.'
        args = magic_arguments.parse_argstring(self.autoreload, line)
        mode = args.mode.lower().removesuffix('-')
        log_fn = logging.getLogger('autoreload').info
        if args.print and args.log: self._reloader._report = lambda msg: (print(msg), log_fn(msg))
        elif args.print: self._reloader._report = print
        elif args.log: self._reloader._report = log_fn
        else: self._reloader._report = lambda msg: None
        self._reloader.hide_errors = args.hide_errors

        mode = _MODE_ALIASES.get(mode, mode)
        if mode in ('', 'now'): self._reloader.check(True)
        elif mode in _MODES:
            enabled, check_all, autoload_obj = _MODES[mode]
            self._reloader.enabled = enabled
            if check_all is not None: self._reloader.check_all = check_all
            if autoload_obj is not None: self._reloader.autoload_obj = autoload_obj
        else: raise ValueError(f'Unrecognized autoreload mode "{mode}".')

    @line_magic
    def aimport(self, parameter_s='', stream=None):
        'Import modules and mark them for automatic reloading (prefix with - to exclude).'
        if not parameter_s:
            stream = sys.stdout if stream is None else stream
            if self._reloader.check_all: stream.write('Modules to reload:\nall-except-skipped\n')
            else: stream.write(f"Modules to reload:\n{' '.join(sorted(self._reloader.modules))}\n")
            stream.write(f"\nModules to skip:\n{' '.join(sorted(self._reloader.skip_modules))}\n")
            return
        for mod in (m.strip() for m in parameter_s.split(',')):
            if not mod: continue
            if mod.startswith('-'): self._reloader.mark_module_skipped(mod[1:].strip())
            else:
                top_module, top_name = self._reloader.aimport_module(mod)
                self.shell.push({top_name: top_module})

    def pre_run_cell(self, info):
        if self._reloader.enabled:
            try: self._reloader.check()
            except Exception: pass

    def post_run_cell(self, result):
        if self._reloader.enabled and self._reloader.autoload_obj and result.success:
            if result.info and result.info.transformed_cell: self._track_imports_from_code(result.info.transformed_cell)

    def post_execute_hook(self):
        newly_loaded = set(sys.modules) - self.loaded_modules
        for modname in newly_loaded:
            _, pymtime = self._reloader.filename_and_mtime(sys.modules[modname])
            if pymtime is not None: self._reloader.modules_mtimes[modname] = pymtime
        self.loaded_modules.update(newly_loaded)

    def _track_imports_from_code(self, code: str) -> None:
        try: tree = ast.parse(code)
        except (SyntaxError, ValueError): return
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module is not None:
                for alias in node.names: self._reloader.import_from_tracker.add_import(node.module, alias.name, alias.asname or alias.name)


def load_ipython_extension(ip):
    'Load autoreload magics and register pre_run_cell/post_run_cell/post_execute hooks once on ip.'
    if getattr(ip, '_autoreload_magics', None) is not None: return
    auto_reload = AutoreloadMagics(ip)
    ip._autoreload_magics = auto_reload
    ip.register_magics(auto_reload)
    ip.events.register('pre_run_cell', auto_reload.pre_run_cell)
    ip.events.register('post_run_cell', auto_reload.post_run_cell)
    ip.events.register('post_execute', auto_reload.post_execute_hook)


def unload_ipython_extension(ip):
    'Unregister autoreload hooks and magics from ip.'
    auto_reload = getattr(ip, '_autoreload_magics', None)
    if auto_reload is None: return
    hooks = (('pre_run_cell', auto_reload.pre_run_cell), ('post_run_cell', auto_reload.post_run_cell),
        ('post_execute', auto_reload.post_execute_hook))
    for evt, fn in hooks:
        try: ip.events.unregister(evt, fn)
        except ValueError: pass
    for name in ('autoreload', 'aimport'): ip.magics['line'].pop(name, None)
    if hasattr(ip, 'magics_manager'): ip.magics_manager.registry.pop('AutoreloadMagics', None)
    ip._autoreload_magics = None
