'Exception classes for ipycore, compatible with IPython.core.error.'
# Copyright (C) 2008 The IPython Development Team. BSD-3-Clause.

__all__ = ['IPythonCoreError', 'TryNext', 'UsageError', 'StdinNotImplementedError', 'InputRejected']


class IPythonCoreError(Exception): pass


class TryNext(IPythonCoreError):
    'Raise in a hook to fall through to the next registered handler.'


class UsageError(IPythonCoreError):
    'Error in magic invocation or shell usage.'


class StdinNotImplementedError(IPythonCoreError, NotImplementedError):
    'Raised when input() is requested without an interactive stdin handler.'


class InputRejected(Exception):
    'Raised by an AST transformer or guard to prevent execution.'
