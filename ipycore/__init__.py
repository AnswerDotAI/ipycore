"Lightweight in-process InteractiveShell replacement for Python"
# - title: Top-level API

from .display import capture_output, display
from .inputtransformer2 import TransformerManager
from .interactiveshell import ExecutionResult, InteractiveShell

__all__ = ['ExecutionResult', 'InteractiveShell', 'TransformerManager', 'capture_output', 'display']
