'Subprocess checks for ipycore.install(), real IPython isolation, and lazy Matplotlib inline integration.'
# Copyright (c) Answer.AI. Apache-2.0.

import subprocess, sys, textwrap
import pytest


def _run_py(code: str):
    p = subprocess.run([sys.executable, '-c', textwrap.dedent(code)], capture_output=True, text=True)
    assert p.returncode == 0, f'stdout:\n{p.stdout}\nstderr:\n{p.stderr}'


def test_install_subset_and_no_import_side_effects():
    _run_py("""
        import builtins, pickle, sys, ipycore
        orig_main = sys.modules['__main__']
        assert 'IPython' not in sys.modules
        assert 'matplotlib' not in sys.modules
        assert 'traitlets' not in sys.modules
        assert 'ipycore.autoreload' not in sys.modules
        assert not hasattr(builtins, 'display') and not hasattr(builtins, 'get_ipython')

        # Pure InteractiveShell() construction leaves all process globals untouched.
        pure = ipycore.InteractiveShell()
        assert sys.modules['__main__'] is orig_main
        assert 'IPython' not in sys.modules and ipycore.InteractiveShell._instance is None
        assert not hasattr(builtins, 'display') and not hasattr(builtins, 'get_ipython')
        assert pure.user_ns['display'] is ipycore.display and pure.user_ns['get_ipython'] is ipycore.get_ipython
        assert 'display' in pure.user_ns_hidden and 'get_ipython' in pure.user_ns_hidden

        # Explicit shell.install() claims single-process ownership (shims, singleton, __main__, builtins, pickle).
        pure.install()
        ip_mod = sys.modules['IPython']
        assert ip_mod._ipycore is True and ipycore.install() is ip_mod
        assert 'ipycore.autoreload' not in sys.modules
        assert sys.modules['__main__'] is pure.user_module
        assert builtins.get_ipython is ipycore.get_ipython and builtins.display is ipycore.display
        pure.run_cell('class Box: pass\\nb = Box()').raise_error()
        assert type(pickle.loads(pickle.dumps(pure.user_ns['b']))) is pure.user_module.Box

        from IPython import display as disp_mod, get_ipython
        from IPython.display import display as disp_fn, HTML, Markdown
        from IPython.core.getipython import get_ipython as core_get_ipython
        from IPython.core.interactiveshell import InteractiveShell
        from IPython.core.error import UsageError, StdinNotImplementedError
        from IPython.core.extensions import ExtensionManager
        from IPython.core.formatters import BaseFormatter, DisplayFormatter
        from IPython.core import magic, magic_arguments, page
        from IPython.utils.capture import capture_output, CapturedIO, RichOutput

        assert callable(disp_fn) and disp_mod is not disp_fn and callable(capture_output)
        assert get_ipython is core_get_ipython is ipycore.get_ipython
        assert get_ipython() is pure and InteractiveShell.instance() is pure
        assert 'ipycore.autoreload' not in sys.modules

        import IPython.extensions.autoreload as ip_ar
        import ipycore.autoreload as core_ar
        assert ip_ar is core_ar

        for bad in ('IPython.core.profiledir', 'IPython.extensions.nonexistent'):
            try:
                __import__(bad)
                raise AssertionError(f'{bad} should fail')
            except ModuleNotFoundError:
                pass

        # Closing an unrelated shell preserves _instance; closing the installed shell clears it.
        other = ipycore.InteractiveShell()
        other.close()
        assert ipycore.InteractiveShell._instance is pure and get_ipython() is pure
        pure.close()
        assert ipycore.InteractiveShell._instance is None and get_ipython() is None
    """)


def test_install_refuses_to_overwrite_real_ipython():
    pytest.importorskip('IPython')
    _run_py("""
        import IPython, ipycore
        assert not getattr(IPython, '_ipycore', False)
        try:
            ipycore.install()
            raise AssertionError('expected RuntimeError')
        except RuntimeError:
            pass
    """)


def test_matplotlib_inline_lazy_and_without_traitlets():
    pytest.importorskip('matplotlib')
    _run_py("""
        import os, sys, ipycore
        ipycore.install()
        os.environ['MPLBACKEND'] = ipycore.inline_backend_url()
        assert 'matplotlib' not in sys.modules
        assert 'traitlets' not in sys.modules

        sh = ipycore.InteractiveShell.instance()
        with ipycore.capture_output() as cap:
            sh.run_cell('import matplotlib.pyplot as plt\\nplt.plot([1, 2], [3, 4]);\\nplt.gcf()').raise_error()
        assert len([e for e in cap.events if e['type'] == 'display' and 'image/png' in e['data']]) == 1
        assert any(e['type'] == 'result' and 'image/png' in e['data'] for e in cap.events)
        assert 'traitlets' not in sys.modules

        # Closing the installed shell clears _instance; a standalone shell still flushes bare plt.plot via post_execute.
        sh.close()
        assert ipycore.InteractiveShell._instance is None
        with ipycore.InteractiveShell() as standalone:
            with ipycore.capture_output() as scap:
                standalone.run_cell('import matplotlib.pyplot as plt\\nplt.plot([1, 2], [3, 4]);').raise_error()
            assert len([o for o in scap.outputs if 'image/png' in o.data]) == 1

            # Per-shell figure isolation: a second shell with _inline_auto=False neither auto-enables inline nor steals open figs.
            import matplotlib.pyplot as plt
            with standalone.builtin_trap():
                plt.figure(); plt.plot([1, 2])
                open_before = list(plt.get_fignums())
            with ipycore.InteractiveShell() as other:
                other._inline_auto = False
                other.run_cell('import matplotlib.pyplot as plt\\nplt.figure(); plt.plot([3, 4]);').raise_error()
                assert not other._inline_enabled and set(open_before) <= set(plt.get_fignums())
            with ipycore.InteractiveShell() as other_inline:
                with ipycore.capture_output() as ocap:
                    other_inline.run_cell('import matplotlib.pyplot as plt\\nplt.figure(); plt.plot([5, 6]);').raise_error()
                assert len([o for o in ocap.outputs if 'image/png' in o.data]) == 1 and set(open_before) <= set(plt.get_fignums())

        # Execution-local flushing on one shared shell: sidecar post_execute/plt.show cannot steal a suspended parent's plot.
        import asyncio
        with ipycore.InteractiveShell() as shared:
            gate, plotted = asyncio.Event(), asyncio.Event()
            shared.user_ns.update(gate=gate, plotted=plotted)
            async def _concurrent_mpl():
                async def _parent():
                    with ipycore.capture_output() as cap:
                        await shared.run_cell_async('import matplotlib.pyplot as plt\\nplt.figure(); plt.plot([1, 2])\\nplotted.set()\\nawait gate.wait()')
                    return cap.outputs
                async def _sidecar():
                    await plotted.wait()
                    with ipycore.capture_output() as c1: await shared.run_cell_async('1 + 1')
                    with ipycore.capture_output() as c2: await shared.run_cell_async('import matplotlib.pyplot as plt\\nplt.figure(); plt.plot([3, 4])')
                    with ipycore.capture_output() as c3: await shared.run_cell_async('import matplotlib.pyplot as plt\\nplt.show()')
                    gate.set()
                    return c1.outputs, c2.outputs, c3.outputs
                p_outs, (s1, s2, s3) = await asyncio.gather(_parent(), _sidecar())
                assert not any('image/png' in o.data for o in s1)
                assert len([o for o in s2 if 'image/png' in o.data]) == 1
                assert not any('image/png' in o.data for o in s3)
                assert len([o for o in p_outs if 'image/png' in o.data]) == 1
            asyncio.run(_concurrent_mpl())

            # Figures created under plt.ioff() in a finished cell flush with the next interactive plot in the same session,
            # while a different session on the shared shell does not steal them.
            class _Sess:
                execution_count = 1
                last_execution_result = None
            sess_a, sess_b = _Sess(), _Sess()
            with shared.execution_context(session=sess_a), ipycore.capture_output() as ioff_c1:
                shared.run_cell('with plt.ioff(): plt.figure(); plt.plot([7, 8])').raise_error()
            assert not any('image/png' in o.data for o in ioff_c1.outputs)
            with shared.execution_context(session=sess_b), ipycore.capture_output() as ioff_other:
                shared.run_cell('plt.figure(); plt.plot([9, 10])').raise_error()
            assert len([o for o in ioff_other.outputs if 'image/png' in o.data]) == 1
            with shared.execution_context(session=sess_a), ipycore.capture_output() as ioff_c2:
                shared.run_cell('plt.figure(); plt.plot([11, 12])').raise_error()
            assert len([o for o in ioff_c2.outputs if 'image/png' in o.data]) == 2
        plt.close('all')
    """)


def test_matplotlib_inline_fallback_url_and_child_subprocess():
    pytest.importorskip('matplotlib')
    _run_py("""
        import os, subprocess, sys, ipycore
        from importlib.machinery import PathFinder

        # Standalone InteractiveShell() without ipycore.install() uses ipycore.inline without importing IPython/traitlets.
        assert ipycore.inline_backend_url() == 'module://ipycore.inline'
        with ipycore.InteractiveShell() as sh, ipycore.capture_output() as cap:
            sh.run_cell('%matplotlib inline\\nimport matplotlib.pyplot as plt\\nplt.plot([1, 2]);').raise_error()
        import matplotlib
        assert matplotlib.get_backend() == 'module://ipycore.inline'
        assert 'IPython' not in sys.modules and 'traitlets' not in sys.modules
        assert len([o for o in cap.outputs if 'image/png' in o.data]) == 1

        # With ipycore.install() and missing disk IPython, inline_backend_url() falls back to ipycore.inline
        # while the in-process matplotlib_inline shim and child subprocess both work.
        orig = PathFinder.find_spec
        PathFinder.find_spec = classmethod(lambda cls, name, *a, **kw: None if name == 'IPython' else orig(name, *a, **kw))
        ipycore.install()
        url = ipycore.inline_backend_url()
        assert url == 'module://ipycore.inline'
        from matplotlib_inline.backend_inline import flush_figures
        assert callable(flush_figures) and 'traitlets' not in sys.modules

        p = subprocess.run([sys.executable, '-c', 'import matplotlib.pyplot as plt; plt.plot([1, 2])'],
            env={**os.environ, 'MPLBACKEND': url}, capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
    """)


def test_install_io_concurrent_sinks_and_default_stdin():
    _run_py("""
        import asyncio, sys, threading
        import ipycore
        from ipycore import CaptureSink, InteractiveShell, use_sink
        from ipycore.error import StdinNotImplementedError

        # Calling install_io() while another thread holds a temporary use_sink() proxy keeps permanent proxies installed.
        entered, installed_ev = threading.Event(), threading.Event()
        pre_sink = CaptureSink()
        def _pre_worker():
            with use_sink(pre_sink):
                entered.set()
                installed_ev.wait(5)
                print('after-install')
        pt = threading.Thread(target=_pre_worker)
        pt.start(); entered.wait(5)
        ipycore.install_io(allow_stdin=False)
        proxy_out = sys.stdout
        installed_ev.set(); pt.join()
        assert sys.stdout is proxy_out and [e['text'] for e in pre_sink.events] == ['after-install\\n']
        try:
            input('blocked')
            raise AssertionError('expected StdinNotImplementedError')
        except StdinNotImplementedError:
            pass

        sh = InteractiveShell()
        barrier = threading.Barrier(2)
        s1, s2 = CaptureSink(), CaptureSink()

        def worker(sink, label):
            with use_sink(sink):
                assert sys.stdout is proxy_out
                barrier.wait(timeout=5)
                sh.run_cell(f"print('{label}'); display({{'text/plain': '{label}-disp'}}, raw=True)").raise_error()
                barrier.wait(timeout=5)

        t1 = threading.Thread(target=worker, args=(s1, 'live'))
        t2 = threading.Thread(target=worker, args=(s2, 'offline'))
        t1.start(); t2.start()
        t1.join(); t2.join()
        assert [e['text'] for e in s1.events if e['type'] == 'stream'] == ['live\\n']
        assert [e['data']['text/plain'] for e in s1.events if e['type'] == 'display'] == ['live-disp']
        assert [e['text'] for e in s2.events if e['type'] == 'stream'] == ['offline\\n']
        assert [e['data']['text/plain'] for e in s2.events if e['type'] == 'display'] == ['offline-disp']

        # Verify fastcore.aio.enable_async_magics(fmt=...) stays compatible with native async magics.
        from fastcore.aio import enable_async_magics
        sh2 = InteractiveShell()
        async def _amag(line): return f'hi:{line}'
        sh2.register_magic_function(_amag, 'line', 'amag')
        enable_async_magics(sh2, fmt=str.upper)
        assert asyncio.run(sh2.run_cell_async('%amag world')).result == 'HI:WORLD'
    """)
