'Magic classes, decorators, and manager compatible with IPython.core.magic.'
# Copyright (C) 2001 Janko Hauser; 2001 Fernando Perez; 2008 The IPython Development Team. BSD-3-Clause.

import os, sys
from getopt import GetoptError, getopt

from fastcore.basics import AttrDict

from .error import UsageError
from .script import arg_split

__all__ = [
    'MAGIC_NO_VAR_EXPAND_ATTR', 'MAGIC_OUTPUT_CAN_BE_SILENCED',
    'Magics', 'MagicsManager',
    'magics_class', 'line_magic', 'cell_magic', 'line_cell_magic',
    'register_line_magic', 'register_cell_magic', 'register_line_cell_magic',
    'needs_local_scope', 'no_var_expand', 'output_can_be_silenced',
    'record_magic', 'validate_type', 'magic_kinds', 'magic_spec', 'magic_escapes',
]

MAGIC_NO_VAR_EXPAND_ATTR = '_ipython_magic_no_var_expand'
MAGIC_OUTPUT_CAN_BE_SILENCED = '_ipython_magic_output_can_be_silenced'
_MAGIC_ATTR = '_ipycore_magics'

magic_kinds = ('line', 'cell')
magic_spec = ('line', 'cell', 'line_cell')
magic_escapes = dict(line='%', cell='%%')


def validate_type(magic_kind):
    if magic_kind not in magic_spec: raise ValueError(f'magic_kind must be one of {magic_spec}, {magic_kind!r} given')


def record_magic(dct, magic_kind, magic_name, func):
    'Store func in a {line, cell} magic registry under magic_name.'
    if magic_kind == 'line_cell': dct['line'][magic_name] = dct['cell'][magic_name] = func
    else: dct[magic_kind][magic_name] = func


def needs_local_scope(func):
    'Mark a magic function as requiring caller local_ns.'
    func.needs_local_scope = True
    return func


def no_var_expand(magic_func):
    'Mark a magic function to opt out of $var / {expr} expansion on its argument line.'
    setattr(magic_func, MAGIC_NO_VAR_EXPAND_ATTR, True)
    return magic_func


def output_can_be_silenced(magic_func):
    'Mark a magic function so a trailing semicolon silences its return value.'
    setattr(magic_func, MAGIC_OUTPUT_CAN_BE_SILENCED, True)
    return magic_func


def magics_class(cls):
    'Class decorator collecting @line_magic, @cell_magic, and @line_cell_magic methods on a Magics subclass.'
    cls.registered = True
    collected = dict(line={}, cell={})
    for base in reversed(cls.__mro__):
        for attr_name, val in vars(base).items():
            for magic_kind, magic_name in getattr(val, _MAGIC_ATTR, ()): record_magic(collected, magic_kind, magic_name, attr_name)
    cls.magics = collected
    return cls


def _method_magic_marker(magic_kind):
    validate_type(magic_kind)
    def _attach(func, name):
        marks = getattr(func, _MAGIC_ATTR, None)
        if marks is None: setattr(func, _MAGIC_ATTR, [(magic_kind, name)])
        else: marks.append((magic_kind, name))
        return func
    def magic_deco(arg):
        if callable(arg): return _attach(arg, arg.__name__)
        if isinstance(arg, str): return lambda func: _attach(func, arg)
        raise TypeError('Decorator can only be called with string or function')
    magic_deco.__doc__ = f'Decorate a Magics method as a {magic_kind} magic.'
    return magic_deco


def _resolve_active_shell(caller):
    for ns in ('f_locals', 'f_globals', 'f_builtins'):
        fn = getattr(caller, ns).get('get_ipython')
        if fn is not None:
            ip = fn()
            if ip is not None: return ip
            raise NameError('Decorator requires an active InteractiveShell from get_ipython()')
    from .interactiveshell import get_ipython
    if (ip := get_ipython()) is not None: return ip
    raise NameError('Decorator can only run in context where `get_ipython` exists')


def _function_magic_marker(magic_kind):
    validate_type(magic_kind)
    def magic_deco(arg):
        ip = _resolve_active_shell(sys._getframe(1))
        if callable(arg):
            ip.register_magic_function(arg, magic_kind, arg.__name__)
            return arg
        if isinstance(arg, str):
            def mark(func):
                ip.register_magic_function(func, magic_kind, arg)
                return func
            return mark
        raise TypeError('Decorator can only be called with string or function')
    magic_deco.__doc__ = f'Register a standalone function as a {magic_kind} magic on the active shell.'
    return magic_deco


line_magic = _method_magic_marker('line')
cell_magic = _method_magic_marker('cell')
line_cell_magic = _method_magic_marker('line_cell')

register_line_magic = _function_magic_marker('line')
register_cell_magic = _function_magic_marker('cell')
register_line_cell_magic = _function_magic_marker('line_cell')


def _store_opt(odict, opt, val, list_all):
    key = opt[2:] if opt.startswith('--') else opt[1:]
    if key not in odict: odict[key] = [val] if list_all else val
    elif isinstance(odict[key], list): odict[key].append(val)
    else: odict[key] = [odict[key], val]


class Magics:
    'Base class for magic collections decorated with @magics_class.'
    magics = {}
    registered = False
    shell = None

    def __init__(self, shell=None, **kwargs):
        if not self.__class__.registered: raise ValueError('Magics subclass without registration - did you forget to apply @magics_class?')
        self.shell = shell
        class_magics = self.magics
        self.magics = {mtype: {name: getattr(self, meth) if isinstance(meth, str) else meth
            for name, meth in class_magics[mtype].items()} for mtype in magic_kinds}

    def parse_options(self, arg_str, opt_str, *long_opts, **kwargs):
        'Parse getopt-style options on a magic line, returning (AttrDict(opts), remaining_args).'
        mode = kwargs.get('mode', 'string')
        if mode not in ('string', 'list'): raise ValueError(f'incorrect mode given: {mode}')
        list_all, posix, strict = kwargs.get('list_all', False), kwargs.get('posix', os.name == 'posix'), kwargs.get('strict', True)
        preserve_non_opts = kwargs.get('preserve_non_opts', False)
        remainder, odict, args = arg_str, {}, arg_str.split()
        if args:
            try: opts, args = getopt(arg_split(arg_str, posix, strict), opt_str, long_opts)
            except GetoptError as e:
                allowed = ' '.join(('', *long_opts)) if long_opts else ''
                raise UsageError(f'{e.msg} (allowed: "{opt_str}"{allowed})') from e
            for o, a in opts:
                if mode == 'string' and preserve_non_opts: remainder = remainder.replace(o, '', 1).replace(a, '', 1)
                _store_opt(odict, o, a, list_all)
        if mode == 'string': args = remainder.lstrip() if preserve_non_opts else ' '.join(args)
        return AttrDict(odict), args


class MagicsManager:
    'Registry of line and cell magic functions and Magics class instances.'
    def __init__(self, shell=None):
        self.shell = shell
        self.magics = dict(line={}, cell={})
        self.registry = {}

    def lsmagic(self): return self.magics

    def register(self, *magic_objects):
        'Register one or more @magics_class classes or Magics instances.'
        for m in magic_objects:
            if not getattr(m, 'registered', False):
                raise ValueError(f'Class of magics {m!r} was constructed without the @magics_class decorator')
            if isinstance(m, type): m = m(shell=self.shell)
            self.registry[m.__class__.__name__] = m
            for mtype in magic_kinds: self.magics[mtype].update(m.magics[mtype])

    def register_function(self, func, magic_kind='line', magic_name=None):
        'Register a standalone callable as a line, cell, or line_cell magic.'
        validate_type(magic_kind)
        record_magic(self.magics, magic_kind, magic_name or func.__name__, func)
