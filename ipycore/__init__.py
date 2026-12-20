"Lightweight in-process Python execution shell with composable sessions, sinks, and IPython compatibility."
# - title: Top-level API

from .display import display
from .install import inline_backend_url, install
from .io import CaptureSink, CapturedIO, INHERIT, IOSink, RichOutput, capture_output, install_io, use_sink
from .shell import RunResult, Session, Shell, active_shell
from .transform import check_complete, mask_lines, transform_cell

__all__ = ['CaptureSink', 'CapturedIO', 'INHERIT', 'IOSink', 'RichOutput', 'RunResult', 'Session', 'Shell',
           'active_shell', 'capture_output', 'check_complete', 'display', 'inline_backend_url', 'install',
           'install_io', 'mask_lines', 'transform_cell', 'use_sink']
