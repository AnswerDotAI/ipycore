"Lightweight in-process InteractiveShell replacement for Python"
# - title: Top-level API

from .display import display
from .inputtransformer2 import TransformerManager
from .install import inline_backend_url, install
from .interactiveshell import ExecutionContext, ExecutionResult, InteractiveShell, get_ipython
from .io import CaptureSink, CapturedIO, INHERIT, IOSink, RichOutput, capture_output, install_io, use_sink

__all__ = ['CaptureSink', 'CapturedIO', 'ExecutionContext', 'ExecutionResult', 'INHERIT', 'IOSink',
           'InteractiveShell', 'RichOutput', 'TransformerManager', 'capture_output', 'display',
           'get_ipython', 'inline_backend_url', 'install', 'install_io', 'use_sink']
