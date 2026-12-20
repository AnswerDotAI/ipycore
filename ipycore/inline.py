'Inline Matplotlib figures for cell execution.'
# Copyright (c) IPython Development Team. BSD-3-Clause.
from functools import partial
from io import BytesIO
import threading, weakref

import matplotlib
from matplotlib import colors, pyplot as plt
from matplotlib._pylab_helpers import Gcf
from matplotlib.backend_bases import FigureCanvasBase
from matplotlib.backends import backend_agg
from matplotlib.backends.backend_agg import FigureCanvasAgg as FigureCanvas
from matplotlib.figure import Figure
from fastcore.xtras import png_size

from .display import display
from .install import inline_backend_url
from .shell import _exec_ctx, active_shell

__all__ = ['FigureCanvas', 'new_figure_manager', 'new_figure_manager_given_figure', 'show', 'flush_figures',
    'print_figure', 'retina_figure', 'select_figure_format', 'configure_inline_support',
    'set_matplotlib_formats', 'set_matplotlib_close']

_INLINE_BACKENDS = ('inline', 'module://matplotlib_inline.backend_inline', 'module://ipycore.inline')
_INLINE_MIMES = ('image/png', 'image/svg+xml')
_close_figures = True
_inline_lock = threading.Lock()


def _current_backend():
    if matplotlib.__version_info__ >= (3, 10): return matplotlib.get_backend(auto_select=False)
    return matplotlib.rcParams._get('backend')


def _ensure_inline(shell):
    if shell is None or shell._inline_enabled or not getattr(shell, '_inline_auto', True): return
    with _inline_lock:
        if shell._inline_enabled or not getattr(shell, '_inline_auto', True): return
        shell.events.register('post_execute', flush_figures)
        shell._inline_enabled = True
        select_figure_format(shell, shell._figure_format)
        if not matplotlib.is_interactive(): matplotlib.interactive(True)


def _ref(manager, attr):
    ref = getattr(manager, attr, None)
    return ref() if ref is not None else None


def _owner_matches(manager, shell, ctx):
    ref = getattr(manager, '_ipycore_session', None)
    if ref is None: return True
    sess = ref()
    if sess is None or sess.shell is not shell: return False
    return ctx is None or sess is ctx.session


def _managers_for(shell, ctx):
    out = []
    for m in Gcf.get_all_fig_managers():
        mc = _ref(m, '_ipycore_ctx')
        if ctx is not None and mc is ctx: out.append(m)
        elif (mc is None or not mc._active) and _owner_matches(m, shell, ctx): out.append(m)
    return out


def close_shell_figures(shell):
    'Close open pyplot figure managers owned by `shell`.'
    for m in list(Gcf.get_all_fig_managers()):
        if (sess := _ref(m, '_ipycore_session')) is not None and sess.shell is shell: Gcf.destroy(m)


def close_session_figures(session):
    'Close open pyplot figure managers owned by `session`.'
    for m in list(Gcf.get_all_fig_managers()):
        if _ref(m, '_ipycore_session') is session: Gcf.destroy(m)


def new_figure_manager(num, *args, FigureClass=Figure, **kwargs): return new_figure_manager_given_figure(num, FigureClass(*args, **kwargs))


def new_figure_manager_given_figure(num, figure):
    manager = backend_agg.new_figure_manager_given_figure(num, figure)
    if not hasattr(figure, 'show'): figure.show = lambda *a: display(figure, metadata=_fetch_figure_metadata(figure))
    ctx = _exec_ctx.get()
    shell = ctx.shell if ctx is not None else active_shell()
    sess = ctx.session if ctx is not None else (shell.default_session if shell is not None else None)
    manager._ipycore_ctx = weakref.ref(ctx) if ctx is not None else None
    manager._ipycore_session = weakref.ref(sess) if sess is not None else None
    if shell is not None and _current_backend() in _INLINE_BACKENDS: _ensure_inline(shell)
    if matplotlib.is_interactive():
        if ctx is not None: ctx.inline_draw_called = True
        else: show._draw_called = True
    return manager


def _fetch_figure_metadata(fig):
    if colors.to_rgba(fig.get_facecolor())[3] < .5:
        ticks = [label.get_color() for ax in fig.axes for axis in (ax.xaxis, ax.yaxis) for label in axis.get_ticklabels()]
        light = colors.to_rgba_array(ticks)[:, :3].dot((.299, .587, .114)) > .5
        if light.size and (light == light[0]).all(): return {"needs_background": "dark" if light[0] else "light"}


def show(close=None, block=None):
    'Publish and optionally close open pyplot figures belonging to the active session (excluding other active executions).'
    if close is None: close = _close_figures
    ctx = _exec_ctx.get()
    shell = ctx.shell if ctx is not None else active_shell()
    _ensure_inline(shell)
    managers = _managers_for(shell, ctx)
    try:
        for manager in managers:
            fig = manager.canvas.figure
            display(fig, metadata=_fetch_figure_metadata(fig))
    finally:
        if close:
            for manager in managers: plt.close(manager.canvas.figure)


show._draw_called = False


def flush_figures():
    ctx = _exec_ctx.get()
    if ctx is not None:
        if not ctx.inline_draw_called: return
        try: show()
        except Exception: ctx.shell.showtraceback()
        finally: ctx.inline_draw_called = False
        return
    if not show._draw_called: return
    ip = active_shell()
    try: show()
    except Exception:
        if ip is None: raise
        ip.showtraceback()
    finally: show._draw_called = False


def print_figure(fig, fmt="png"):
    if not fig.axes and not fig.lines: return
    dpi = fig.dpi
    if fmt == "retina": dpi,fmt = dpi*2,"png"
    buf = BytesIO()
    if fig.canvas is None: FigureCanvasBase(fig)
    fig.canvas.print_figure(buf, format=fmt, dpi=dpi, bbox_inches="tight", facecolor=fig.get_facecolor(), edgecolor=fig.get_edgecolor())
    data = buf.getvalue()
    return data.decode("utf-8") if fmt == "svg" else data


def retina_figure(fig):
    data = print_figure(fig, "retina")
    if data is None: return
    width,height = png_size(BytesIO(data))
    return data, {"width": width//2, "height": height//2}


def select_figure_format(shell, fmt):
    for mime in _INLINE_MIMES: shell.register_formatter(mime, Figure, None)
    if fmt == "svg": shell.register_formatter("image/svg+xml", Figure, partial(print_figure, fmt="svg"))
    else: shell.register_formatter("image/png", Figure, retina_figure if fmt == "retina" else print_figure)


def set_matplotlib_formats(*formats, **kwargs):
    shell = active_shell()
    if shell is not None and formats: shell._set_figure_format(formats[0])


def set_matplotlib_close(close=True):
    global _close_figures
    _close_figures = bool(close)


def configure_inline_support(shell, fmt=None):
    'Publish inline figures at the end of each cell.'
    shell._inline_auto = True
    if fmt is not None and fmt not in _INLINE_BACKENDS: shell._set_figure_format(fmt)
    matplotlib.interactive(True)
    plt.switch_backend(inline_backend_url())
    _ensure_inline(shell)


def _enable_matplotlib_integration():
    ip = active_shell()
    if ip is not None and _current_backend() in _INLINE_BACKENDS:
        matplotlib.interactive(True)
        _ensure_inline(ip)


_enable_matplotlib_integration()
