'Tests for lazy core autoreload extension (modes 0-2, superreload, and aimport).'
# Adapted from IPython/tests/test_zzz_autoreload.py (BSD-3-Clause).

import importlib, logging, logging.handlers, os, pickle, sys, textwrap

import pytest

from ipycore import Shell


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
    sh = Shell()
    helper = _ModHelper(tmp_path)
    yield sh, helper
    sh.extension_manager.unload_extension('autoreload')
    for name in helper.created: sys.modules.pop(name, None)


def test_autoreload_load_unload_reload_once(ar_env):
    sh, _ = ar_env
    sh.run_cell('%load_ext autoreload').raise_error()
    evts = ('pre_run_cell', 'post_execute')
    assert [len(sh.events.callbacks[e]) for e in evts] == [1, 1]

    # Direct repeat load_ipython_extension must not duplicate callbacks.
    import ipycore.autoreload as ar_mod
    ar_mod.load_ipython_extension(sh)
    assert [len(sh.events.callbacks[e]) for e in evts] == [1, 1]

    sh.run_cell('%reload_ext autoreload').raise_error()
    assert [len(sh.events.callbacks[e]) for e in evts] == [1, 1]

    sh.run_cell('%unload_ext autoreload').raise_error()
    assert 'autoreload' not in sh.magics['line']
    assert [len(sh.events.callbacks[e]) for e in evts] == [0, 0]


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
            def __init__(self, x): self.x,self.version = x,1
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
            def __init__(self, x): self.x,self.version = x,2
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
    assert sh.run_cell('obj.version, Baz(9).version, Baz(9).added()').result == (1, 2, 'new')
    assert not hasattr(sys.modules[mod_name], 'z')
    assert not hasattr(sh.user_ns['obj'], 'zzz')
    assert isinstance(sh.user_ns['obj'], sys.modules[mod_name].Baz)
    assert pickle.dumps(sh.user_ns['obj'])

    # Deleted file does not crash or clobber state.
    path.unlink()
    sh.run_cell('pass').raise_error()
    assert sh.run_cell('foo(0)').result == 4


def test_autoreload_array_attributes(ar_env):
    pytest.importorskip('numpy')
    sh, mods = ar_env
    sh.run_cell('%load_ext autoreload\n%autoreload 2').raise_error()
    src = r"""import numpy as np
class Grid:
    axes = (np.array([0, 1]), np.array([2, 3]))"""
    name, path = mods.new(src)
    sh.run_cell(f'from {name} import Grid\ngrid = Grid()').raise_error()
    mods.rewrite(path, src.replace('[2, 3]', '[4, 5]'))
    assert sh.run_cell('grid.axes[1].tolist(), Grid.axes[1].tolist()').result == ([4, 5], [4, 5])


def test_autoreload_mode1_aimport_modes_and_reporting(ar_env, capsys):
    sh, mods = ar_env
    sh.run_cell('%load_ext autoreload').raise_error()
    mod_name, path = mods.new('val = 1\n')
    sh.run_cell('%autoreload explicit').raise_error()
    sh.run_cell(f'%aimport {mod_name}').raise_error()
    assert mod_name in sh.user_ns and sh.user_ns[mod_name].val == 1

    sh.run_cell('%aimport').raise_error()
    assert f'Modules to reload:\n{mod_name}' in capsys.readouterr().out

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
    other, other_path = mods.new('val = 10')
    sh.run_cell(f'%aimport -{mod_name}, {other}').raise_error()
    mods.rewrite(path, 'val = 3\n')
    mods.rewrite(other_path, 'val = 11')
    sh.run_cell('pass').raise_error()
    assert sh.user_ns[mod_name].val == 2
    assert sh.user_ns[other].val == 11

    sh.run_cell(f'%aimport {mod_name}').raise_error()
    sh.run_cell('%autoreload now').raise_error()
    assert sh.user_ns[mod_name].val == 3

    for bad in ('invalid_mode', '3', 'complete'): assert isinstance(sh.run_cell(f'%autoreload {bad}').error, ValueError)

    # KeyboardInterrupt during superreload restores module.__dict__ cleanly.
    from ipycore.autoreload import superreload
    mod = sys.modules[mod_name]
    mods.rewrite(path, 'partial = 4\nraise KeyboardInterrupt')
    with pytest.raises(KeyboardInterrupt): superreload(mod)
    assert mod.val == 3 and not hasattr(mod, 'partial')
