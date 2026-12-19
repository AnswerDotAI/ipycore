'Decorator-based argparse option handling for magics, compatible with IPython.core.magic_arguments.'
# Copyright (C) 2010-2011, IPython Development Team. BSD-3-Clause.

import argparse, re, textwrap

from .error import UsageError
from .script import arg_split

__all__ = ['magic_arguments', 'argument', 'argument_group', 'kwds', 'defaults', 'parse_argstring',
           'MagicArgumentParser', 'construct_parser', 'real_name']

NAME_RE = re.compile(r'[a-zA-Z][a-zA-Z0-9_-]*$')


def _dedent(text):
    'Dedent text while preserving an unindented first line, matching IPython.utils.text.dedent.'
    if text.startswith('\n') or '\n' not in text: return textwrap.dedent(text)
    first, rest = text.split('\n', 1)
    return '\n'.join((first, textwrap.dedent(rest)))


class MagicHelpFormatter(argparse.RawDescriptionHelpFormatter):
    def _fill_text(self, text, width, indent): return argparse.RawDescriptionHelpFormatter._fill_text(self, _dedent(text), width, indent)

    def _format_action_invocation(self, action):
        if not action.option_strings:
            metavar, = self._metavar_formatter(action, action.dest)(1)
            return metavar
        if action.nargs == 0: return ', '.join(action.option_strings)
        args_string = self._format_args(action, action.dest.upper())
        if not NAME_RE.match(args_string): args_string = f'<{args_string}>'
        return ', '.join(f'{opt} {args_string}' for opt in action.option_strings)

    def add_usage(self, usage, actions, groups, prefix='::\n\n  %'): super().add_usage(usage, actions, groups, prefix)


class MagicArgumentParser(argparse.ArgumentParser):
    'ArgumentParser variant raising UsageError instead of exiting.'
    def __init__(self, prog=None, usage=None, description=None, epilog=None, parents=None, formatter_class=MagicHelpFormatter,
        prefix_chars='-', argument_default=None, conflict_handler='error', add_help=False):
        super().__init__(prog=prog, usage=usage, description=description, epilog=epilog, parents=[] if parents is None else parents,
            formatter_class=formatter_class, prefix_chars=prefix_chars, argument_default=argument_default,
            conflict_handler=conflict_handler, add_help=add_help)

    def error(self, message): raise UsageError(message)

    def parse_argstring(self, argstring, *, partial=False):
        argv = arg_split(argstring, strict=not partial)
        return self.parse_known_args(argv) if partial else self.parse_args(argv)


def real_name(magic_func):
    'Return the effective magic name, stripping any leading magic_ prefix.'
    return getattr(magic_func, 'argcmd_name', magic_func.__name__.removeprefix('magic_'))


def construct_parser(magic_func):
    'Build and attach a MagicArgumentParser from stacked @argument decorators and update __doc__.'
    kw = dict(getattr(magic_func, 'argcmd_kwds', {}))
    kw.setdefault('description', getattr(magic_func, '__doc__', None))
    parser = MagicArgumentParser(real_name(magic_func), **kw)
    group = None
    for deco in reversed(magic_func.decorators):
        res = deco.add_to_parser(parser, group)
        if res is not None: group = res
    magic_func.__doc__ = parser.format_help()
    return parser


def parse_argstring(magic_func, argstring, *, partial=False):
    'Parse a magic argument line with the parser attached by @magic_arguments.'
    return magic_func.parser.parse_argstring(argstring, partial=partial)


class ArgDecorator:
    def __call__(self, func):
        if not getattr(func, 'has_arguments', False):
            func.has_arguments = True
            func.decorators = []
        func.decorators.append(self)
        return func

    def add_to_parser(self, parser, group): pass


class magic_arguments(ArgDecorator):
    def __init__(self, name=None): self.name = name

    def __call__(self, func):
        if not getattr(func, 'has_arguments', False):
            func.has_arguments = True
            func.decorators = []
        if self.name is not None: func.argcmd_name = self.name
        func.parser = construct_parser(func)
        return func


class ArgMethodWrapper(ArgDecorator):
    _method_name: str

    def __init__(self, *args, **kwds): self.args, self.kwds = args, kwds

    def add_to_parser(self, parser, group): getattr(parser if group is None else group, self._method_name)(*self.args, **self.kwds)


class argument(ArgMethodWrapper):
    _method_name = 'add_argument'


class defaults(ArgMethodWrapper):
    _method_name = 'set_defaults'


class argument_group(ArgMethodWrapper):
    def add_to_parser(self, parser, group): return parser.add_argument_group(*self.args, **self.kwds)


class kwds(ArgDecorator):
    def __init__(self, **kwds): self.kwds = kwds

    def __call__(self, func):
        func = super().__call__(func)
        func.argcmd_kwds = self.kwds
        return func
