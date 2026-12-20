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

        # Pure Shell() construction leaves all process globals untouched.
        pure = ipycore.Shell()
        assert sys.modules['__main__'] is orig_main
        assert 'IPython' not in sys.modules and ipycore.active_shell() is None
        assert not hasattr(builtins, 'display') and not hasattr(builtins, 'get_ipython')
        assert pure.ns['display'] is ipycore.display and pure.ns['get_ipython'] is ipycore.active_shell
        assert 'display' in pure.user_ns_hidden and 'get_ipython' in pure.user_ns_hidden
        assert not hasattr(pure, 'whos') and not hasattr(pure, 'cd')

        # Explicit shell.install() claims single-process ownership (shims, singleton, __main__, builtins, pickle).
        pure.install()
        ip_mod = sys.modules['IPython']
        assert ip_mod._ipycore is True and ipycore.install() is ip_mod
        assert 'ipycore.autoreload' not in sys.modules
        assert sys.modules['__main__'] is pure.user_module
        assert builtins.get_ipython is ipycore.active_shell and builtins.display is ipycore.display
        pure.run('class Box: pass\\nb = Box()').raise_error()
        assert type(pickle.loads(pickle.dumps(pure.ns['b']))) is pure.user_module.Box

        from IPython import display as disp_mod, get_ipython
        from IPython.display import display as disp_fn, HTML, Markdown
        from IPython.core.getipython import get_ipython as core_get_ipython
        from IPython.core.interactiveshell import ExecutionResult, InteractiveShell
        from IPython.core import inputtransformer2 as ip_ipt2
        from IPython.core.error import UsageError, StdinNotImplementedError
        from IPython.core.extensions import ExtensionManager
        from IPython.core.formatters import BaseFormatter, DisplayFormatter
        from IPython.core import magic, magic_arguments, page
        from IPython.utils.capture import capture_output, CapturedIO, RichOutput
        import ipycore.transform as core_transform

        assert callable(disp_fn) and disp_mod is not disp_fn and callable(capture_output)
        assert get_ipython is core_get_ipython is ipycore.active_shell
        assert InteractiveShell is ipycore.Shell and ExecutionResult is ipycore.RunResult and ip_ipt2 is core_transform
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

        # Closing an unrelated shell preserves _instance; uninstall/close on the installed shell clears it.
        other = ipycore.Shell()
        other.close()
        assert ipycore.active_shell() is pure and get_ipython() is pure
        pure.close()
        assert ipycore.active_shell() is None and get_ipython() is None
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

        sh = ipycore.Shell.instance()
        with ipycore.capture_output() as cap:
            sh.run('import matplotlib.pyplot as plt\\nplt.plot([1, 2], [3, 4]);\\nplt.gcf()').raise_error()
        assert len([e for e in cap.events if e['type'] == 'display' and 'image/png' in e['data']]) == 1
        assert any(e['type'] == 'result' and 'image/png' in e['data'] for e in cap.events)
        assert 'traitlets' not in sys.modules

        # Closing the installed shell clears _instance; a standalone shell still flushes bare plt.plot via post_execute.
        sh.close()
        assert ipycore.active_shell() is None
        with ipycore.Shell() as standalone:
            with ipycore.capture_output() as scap:
                standalone.run('import matplotlib.pyplot as plt\\nplt.plot([1, 2], [3, 4]);').raise_error()
            assert len([o for o in scap.outputs if 'image/png' in o.data]) == 1

            # Per-shell figure isolation: a second shell with inline_mpl=False neither auto-enables inline nor steals open figs.
            import matplotlib.pyplot as plt
            with standalone.builtin_trap():
                plt.figure(); plt.plot([1, 2])
                open_before = list(plt.get_fignums())
            with ipycore.Shell(inline_mpl=False) as other:
                other.run('import matplotlib.pyplot as plt\\nplt.figure(); plt.plot([3, 4]);').raise_error()
                other_fig = plt.gcf().number
                assert not other._inline_enabled and set(open_before) <= set(plt.get_fignums())
            assert other_fig not in plt.get_fignums() and set(open_before) <= set(plt.get_fignums())
            with ipycore.Shell() as other_inline:
                with ipycore.capture_output() as ocap:
                    other_inline.run('import matplotlib.pyplot as plt\\nplt.figure(); plt.plot([5, 6]);').raise_error()
                assert len([o for o in ocap.outputs if 'image/png' in o.data]) == 1 and set(open_before) <= set(plt.get_fignums())

            # Nested cell execution inside an outer cell must not flush the outer cell's pending plots.
            plt.close('all')
            with ipycore.capture_output() as outer_cap:
                standalone.run("import matplotlib.pyplot as plt, ipycore\\nplt.figure(); plt.plot([1, 2])\\nwith ipycore.capture_output() as inner_cap:\\n    get_ipython().run('plt.figure(); plt.plot([3, 4])')").raise_error()
            assert len([o for o in standalone.ns['inner_cap'].outputs if 'image/png' in o.data]) == 1
            assert len([o for o in outer_cap.outputs if 'image/png' in o.data]) == 1
        assert plt.get_fignums() == []

        # Execution-local flushing on one shared shell: sidecar post_execute/plt.show cannot steal a suspended parent's plot.
        import asyncio
        with ipycore.Shell() as shared:
            gate, plotted = asyncio.Event(), asyncio.Event()
            shared.ns.update(gate=gate, plotted=plotted)
            async def _concurrent_mpl():
                async def _parent():
                    with ipycore.capture_output() as cap:
                        await shared.arun('import matplotlib.pyplot as plt\\nplt.figure(); plt.plot([1, 2])\\nplotted.set()\\nawait gate.wait()')
                    return cap.outputs
                async def _sidecar():
                    await plotted.wait()
                    with ipycore.capture_output() as c1: await shared.arun('1 + 1')
                    with ipycore.capture_output() as c2: await shared.arun('import matplotlib.pyplot as plt\\nplt.figure(); plt.plot([3, 4])')
                    with ipycore.capture_output() as c3: await shared.arun('import matplotlib.pyplot as plt\\nplt.show()')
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
            sess_a, sess_b = shared.new_session(), shared.new_session()
            with sess_a.bind(), ipycore.capture_output() as ioff_c1:
                shared.run('with plt.ioff(): plt.figure(); plt.plot([7, 8])').raise_error()
            assert not any('image/png' in o.data for o in ioff_c1.outputs)
            with sess_b.bind(), ipycore.capture_output() as ioff_other:
                shared.run('plt.figure(); plt.plot([9, 10])').raise_error()
            assert len([o for o in ioff_other.outputs if 'image/png' in o.data]) == 1
            with sess_a.bind(), ipycore.capture_output() as ioff_c2:
                shared.run('plt.figure(); plt.plot([11, 12])').raise_error()
            assert len([o for o in ioff_c2.outputs if 'image/png' in o.data]) == 2

            # Session.close() closes only figures owned by that session, leaving other sessions' figures intact.
            with sess_a.bind(): shared.run('with plt.ioff(): fig_a = plt.figure().number').raise_error()
            with sess_b.bind(): shared.run('with plt.ioff(): fig_b = plt.figure().number').raise_error()
            sess_a.close()
            assert shared.ns['fig_a'] not in plt.get_fignums() and shared.ns['fig_b'] in plt.get_fignums()
        plt.close('all')
    """)


def test_matplotlib_inline_fallback_url_and_child_subprocess():
    pytest.importorskip('matplotlib')
    _run_py("""
        import os, subprocess, sys, ipycore
        from importlib.machinery import PathFinder

        # Standalone Shell() without ipycore.install() uses ipycore.inline without importing IPython/traitlets.
        assert ipycore.inline_backend_url() == 'module://ipycore.inline'
        with ipycore.Shell() as sh, ipycore.capture_output() as cap:
            sh.run('%matplotlib inline\\nimport matplotlib.pyplot as plt\\nplt.plot([1, 2]);').raise_error()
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
        from ipycore import CaptureSink, Shell, use_sink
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

        sh = Shell()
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
    """)
