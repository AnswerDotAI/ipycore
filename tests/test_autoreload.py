'Tests for lazy core autoreload extension (modes 0-3, superreload, aimport, and ImportFromTracker).'
# Adapted from IPython/tests/test_zzz_autoreload.py (BSD-3-Clause).

import importlib, logging, logging.handlers, os, pickle, sys, textwrap
from io import StringIO

import pytest

from ipycore import InteractiveShell


class _ModHelper:
    'Create and edit temporary importable modules with monotonic mtime bumps (no sleeps).'
    def __init__(self, tmp_path): self.tmp_path, self.created, self._n, self._mtimes = tmp_path, [], 0, {}

    def new(self, code):
        self._n += 1
        name = f'_ipycore_ar_mod_{os.getpid()}_{id(self)}_{self._n}'
        path = self.tmp_path / f'{name}.py'
        path.write_text(textwrap.dedent(code), encoding='utf-8')
        self._mtimes[path] = path.stat().st_mtime
        self.created.append(name)
        importlib.invalidate_caches()
        return name, path

    def rewrite(self, path, code):
        path.write_text(textwrap.dedent(code), encoding='utf-8')
        t = max(path.stat().st_mtime, self._mtimes[path]) + 2.0
        os.utime(path, (t, t))
        self._mtimes[path] = t
        importlib.invalidate_caches()


@pytest.fixture
def ar_env(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    sh = InteractiveShell()
    helper = _ModHelper(tmp_path)
    yield sh, helper
    sh.extension_manager.unload_extension('autoreload')
    for name in helper.created: sys.modules.pop(name, None)


def test_autoreload_load_unload_reload_once(ar_env):
    sh, _ = ar_env
    sh.run_cell('%load_ext autoreload').raise_error()
    evts = ('pre_run_cell', 'post_run_cell', 'post_execute')
    assert [len(sh.events.callbacks[e]) for e in evts] == [1, 1, 1]

    # Direct repeat load_ipython_extension must not duplicate callbacks.
    import ipycore.autoreload as ar_mod
    ar_mod.load_ipython_extension(sh)
    assert [len(sh.events.callbacks[e]) for e in evts] == [1, 1, 1]

    sh.run_cell('%reload_ext autoreload').raise_error()
    assert [len(sh.events.callbacks[e]) for e in evts] == [1, 1, 1]

    sh.run_cell('%unload_ext autoreload').raise_error()
    assert 'autoreload' not in sh.magics['line']
    assert [len(sh.events.callbacks[e]) for e in evts] == [0, 0, 0]


def test_autoreload_mode2_superreload_class_function_enum_and_error(ar_env, capsys):
    sh, mods = ar_env
    sh.run_cell('%load_ext autoreload').raise_error()
    sh.run_cell('%autoreload 2').raise_error()
    mod_name, path = mods.new('''
        from enum import Enum
        x = 9
        z = 123
        def foo(y): return y + 3
        class Baz:
            def __init__(self, x): self.x = x
            def bar(self, y): return self.x + y
            @property
            def quux(self): return 42
            def zzz(self): return 99
        class MyEnum(Enum):
            A = 'A'
            B = 'B'
    ''')

    sh.run_cell(f'import {mod_name}\nfrom {mod_name} import foo, Baz\nobj = Baz(9)').raise_error()
    assert sh.run_cell('foo(0), obj.bar(1), obj.quux, obj.zzz()').result == (3, 10, 42, 99)

    # Syntax error fails once to stderr and preserves previous module state.
    mods.rewrite(path, 'a syntax error\n')
    sh.run_cell('pass').raise_error()
    assert f'[autoreload of {mod_name} failed:' in capsys.readouterr().err
    sh.run_cell('pass').raise_error()
    assert capsys.readouterr().err == ''
    assert sh.run_cell('foo(0)').result == 3

    # Valid edit upgrades function, class methods, properties, deleted methods, Enum, and live instance class for pickle.
    mods.rewrite(path, '''
        from enum import Enum
        x = 10
        def foo(y): return y + 4
        class Baz:
            def __init__(self, x): self.x = x
            def bar(self, y): return self.x + y + 1
            @property
            def quux(self): return 43
            def added(self): return 'new'
        class MyEnum(Enum):
            A = 'A'
            B = 'B'
            C = 'C'
    ''')
    sh.run_cell('pass').raise_error()
    assert capsys.readouterr().err == ''
    assert sh.run_cell(f'{mod_name}.x, foo(0), obj.bar(1), obj.quux, obj.added()').result == (10, 4, 11, 43, 'new')
    assert not hasattr(sh.user_ns['obj'], 'zzz')
    assert isinstance(sh.user_ns['obj'], sys.modules[mod_name].Baz)
    assert pickle.dumps(sh.user_ns['obj'])

    # Deleted file does not crash or clobber state.
    path.unlink()
    sh.run_cell('pass').raise_error()
    assert sh.run_cell('foo(0)').result == 4


def test_autoreload_mode1_aimport_modes_and_reporting(ar_env, capsys):
    sh, mods = ar_env
    sh.run_cell('%load_ext autoreload').raise_error()
    mod_name, path = mods.new('val = 1\n')
    sh.run_cell('%autoreload explicit').raise_error()
    sh.run_cell(f'%aimport {mod_name}').raise_error()
    assert mod_name in sh.user_ns and sh.user_ns[mod_name].val == 1

    stream = StringIO()
    sh._autoreload_magics.aimport('', stream=stream)
    assert f'Modules to reload:\n{mod_name}' in stream.getvalue()

    # Print and log verbosity plus --full / 2- compatibility flags.
    logger = logging.getLogger('autoreload')
    logger.setLevel(logging.INFO)
    handler = logging.handlers.MemoryHandler(capacity=50, flushLevel=logging.CRITICAL)
    logger.addHandler(handler)
    try:
        sh.run_cell('%autoreload 1- -p -l --full').raise_error()
        mods.rewrite(path, 'val = 2\n')
        sh.run_cell('pass').raise_error()
        assert f"Reloading '{mod_name}'." in capsys.readouterr().out
        assert any(f"Reloading '{mod_name}'." in r.getMessage() for r in handler.buffer)
        assert sh.user_ns[mod_name].val == 2
    finally: logger.removeHandler(handler)

    # Skipping via -mod prevents reload until re-enabled.
    sh.run_cell(f'%aimport -{mod_name}').raise_error()
    mods.rewrite(path, 'val = 3\n')
    sh.run_cell('pass').raise_error()
    assert sh.user_ns[mod_name].val == 2

    sh.run_cell(f'%aimport {mod_name}').raise_error()
    sh.run_cell('%autoreload now').raise_error()
    assert sh.user_ns[mod_name].val == 3

    res = sh.run_cell('%autoreload invalid_mode')
    assert isinstance(res.error_in_exec, ValueError)


def test_autoreload_mode3_complete_and_import_conflicts(ar_env):
    sh, mods = ar_env
    sh.run_cell('%load_ext autoreload').raise_error()
    sh.run_cell('%autoreload complete').raise_error()

    # 1. Wildcard import autoloads newly added symbols.
    star_mod, star_path = mods.new('def f1(): return 1\n')
    sh.run_cell(f'from {star_mod} import *').raise_error()
    mods.rewrite(star_path, 'def f1(): return 10\ndef f2(): return 20\nnum = 5\n')
    assert sh.run_cell('f1(), f2(), num').result == (10, 20, 5)

    # 2. Explicit import does not leak unrelated symbols, and alias conflicts resolve to most recent import.
    c_mod, c_path = mods.new('foo = "orig_foo"\nbar = "orig_bar"\n')
    sh.run_cell(f'from {c_mod} import foo as bar').raise_error()
    assert sh.user_ns['bar'] == 'orig_foo'
    sh.run_cell(f'from {c_mod} import bar').raise_error()
    assert sh.user_ns['bar'] == 'orig_bar'
    mods.rewrite(c_path, 'foo = "new_foo"\nbar = "new_bar"\nextra = 99\n')
    sh.run_cell('pass').raise_error()
    assert sh.user_ns['bar'] == 'new_bar' and 'extra' not in sh.user_ns
