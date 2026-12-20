"IPython's cell compiler and traceback source cache."
# Copyright (C) 2010-2011 The IPython Development Team. BSD-3-Clause.

import ast, codeop, hashlib, linecache

__all__ = ['CachingCompiler', 'code_name']


def code_name(code, number=0):
    hash_digest = hashlib.sha1(code.encode("utf-8"), usedforsecurity=False).hexdigest()
    return f'<ipython-input-{number}-{hash_digest[:12]}>'


class CachingCompiler(codeop.Compile):
    def __init__(self, code_name=None):
        super().__init__()
        self.flags |= ast.PyCF_ALLOW_TOP_LEVEL_AWAIT
        if code_name is not None: self.get_code_name = code_name

    def get_code_name(self, raw_code, transformed_code, number): return code_name(raw_code, number)

    def ast_parse(self, source, filename='<unknown>', symbol='exec'):
        "Parse code to an AST with the current compiler flags active."
        return compile(source, filename, symbol, self.flags | ast.PyCF_ONLY_AST, dont_inherit=True)

    def cache(self, transformed_code, number=0, raw_code=None):
        name = self.get_code_name(transformed_code if raw_code is None else raw_code, transformed_code, number)
        # No mtime: linecache.checkcache() must not evict cell source.
        linecache.cache[name] = len(transformed_code), None, [line + '\n' for line in transformed_code.splitlines()], name
        return name
