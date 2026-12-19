'Subprocess checks for ipycore.install(), real IPython isolation, and lazy Matplotlib inline integration.'
# Copyright (c) Answer.AI. Apache-2.0.

import subprocess, sys, textwrap
import pytest


def _run_py(code: str):
    p = subprocess.run([sys.executable, '-c', textwrap.dedent(code)], capture_output=True, text=True)
    assert p.returncode == 0, f'stdout:\n{p.stdout}\nstderr:\n{p.stderr}'


def test_install_subset_and_no_import_side_effects():
    _run_py("""
        import sys, ipycore
        assert 'IPython' not in sys.modules
        assert 'matplotlib' not in sys.modules
        assert 'traitlets' not in sys.modules
        assert 'ipycore.autoreload' not in sys.modules

        ip_mod = ipycore.install()
        assert ip_mod._ipycore is True and ipycore.install() is ip_mod
        assert 'ipycore.autoreload' not in sys.modules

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
        sh = InteractiveShell.instance()
        assert get_ipython() is sh and InteractiveShell.instance() is sh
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
        published = []
        orig_pub = sh.display_pub.publish
        sh.display_pub.publish = lambda data, md=None, **kw: published.append((data, md))

        sh.run_cell('import matplotlib.pyplot as plt\\nplt.plot([1, 2], [3, 4]);\\nplt.gcf()').raise_error()
        assert any('image/png' in d for d, _ in published)
        assert len([d for d, _ in published if 'image/png' in d]) == 1
        assert 'traitlets' not in sys.modules

        # Standalone InteractiveShell() (without InteractiveShell.instance()) flushes bare plt.plot via post_execute.
        ipycore.InteractiveShell.clear_instance()
        standalone = ipycore.InteractiveShell()
        standalone_pub = []
        standalone.display_pub.publish = lambda data, md=None, **kw: standalone_pub.append((data, md))
        standalone.run_cell('import matplotlib.pyplot as plt\\nplt.plot([1, 2], [3, 4]);').raise_error()
        assert len([d for d, _ in standalone_pub if 'image/png' in d]) == 1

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
            other_pub = []
            other_inline.display_pub.publish = lambda data, md=None, **kw: other_pub.append(data)
            other_inline.run_cell('import matplotlib.pyplot as plt\\nplt.figure(); plt.plot([5, 6]);').raise_error()
            assert len([d for d in other_pub if 'image/png' in d]) == 1 and set(open_before) <= set(plt.get_fignums())
        plt.close('all')
    """)


def test_matplotlib_inline_fallback_url_and_child_subprocess():
    pytest.importorskip('matplotlib')
    _run_py("""
        import os, subprocess, sys, ipycore
        from importlib.machinery import PathFinder
        # Simulate environment where matplotlib-inline is installed without IPython (or absent).
        orig = PathFinder.find_spec
        PathFinder.find_spec = classmethod(lambda cls, name, *a, **kw: None if name == 'IPython' else orig(name, *a, **kw))
        ipycore.install()
        url = ipycore.inline_backend_url()
        assert url == 'module://ipycore.inline'
        os.environ['MPLBACKEND'] = url
        # In-process matplotlib_inline.backend_inline import still works via ipycore's stub.
        from matplotlib_inline.backend_inline import flush_figures
        assert callable(flush_figures) and 'traitlets' not in sys.modules

        sh = ipycore.InteractiveShell.instance()
        published = []
        sh.display_pub.publish = lambda data, md=None, **kw: published.append((data, md))
        sh.run_cell('import matplotlib.pyplot as plt\\nplt.plot([1, 2]);\\nplt.gcf()').raise_error()
        assert len([d for d, _ in published if 'image/png' in d]) == 1

        # Child subprocess inheriting MPLBACKEND=module://ipycore.inline must not crash.
        p = subprocess.run([sys.executable, '-c', 'import matplotlib.pyplot as plt; plt.plot([1, 2])'], capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
    """)


def test_ipycore_completion_and_pinfo_without_ty():
    _run_py("""
        import sys, ipycore
        sys.modules['ty'] = None
        sh = ipycore.InteractiveShell()
        sh.ex('my_val = 42')
        assert any(m.text == 'my_val' for m in sh.complete('my_'))
        info = sh.inspect('len')
        assert 'number of items' in info.text.lower()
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
