'ContextVar-backed stdout, stderr, stdin, and display sink routing with thread propagation.'
# Copyright (c) Answer.AI. Apache-2.0.
# CaptureSink/CapturedIO behavior adapted in part from IPython/utils/capture.py (BSD-3-Clause).

import builtins, contextvars, functools, getpass, sys, threading
from concurrent import futures
from contextlib import contextmanager

from .error import StdinNotImplementedError

__all__ = ['INHERIT', 'IOSink', 'CaptureSink', 'RichOutput', 'CapturedIO', 'install_io', 'use_sink',
           'active_display_sink', 'capture_output']

INHERIT = object()


class _NullStream:
    encoding = 'utf-8'
    def write(self, s): return 0 if s is None else len(s)
    def writelines(self, lines): return sum(self.write(line) or 0 for line in lines)
    def flush(self): pass
    def isatty(self): return False


class _SinkStream:
    encoding = 'utf-8'
    def __init__(self, sink, name: str): self.sink, self.name = sink, name

    def write(self, s) -> int:
        if not isinstance(s, str): raise TypeError(f'write() argument must be str, not {type(s).__name__}')
        self.sink.write_stream(self.name, s)
        return len(s)

    def writelines(self, lines) -> int: return sum(self.write(line) for line in lines)
    def flush(self): pass
    def isatty(self) -> bool: return False


class _ContextStream:
    def __init__(self, name: str, fallback, *, permanent: bool = False):
        self.name, self.fallback, self._permanent, self._refs = name, fallback, permanent, 1

    def _target(self):
        for sink in reversed(_sinks.get()):
            if (val := getattr(sink, self.name)) is not INHERIT: return _null_stream if val is None else val
        if self.fallback is not None and not getattr(self.fallback, 'closed', False): return self.fallback
        return sys.__stdout__ if self.name == 'stdout' else sys.__stderr__

    def write(self, value) -> int: return self._target().write(value)
    def writelines(self, lines) -> int: return sum(self.write(line) or 0 for line in lines)
    def flush(self):
        t = self._target()
        if hasattr(t, 'flush'): t.flush()
    def isatty(self) -> bool: return bool(getattr(self._target(), 'isatty', lambda: False)())
    def __getattr__(self, k): return getattr(self._target(), k)


class _ContextStdin:
    def __init__(self, password: bool, fallback, *, permanent: bool = False):
        self.password, self.fallback, self._permanent, self._refs = password, fallback, permanent, 1
        functools.update_wrapper(self, fallback, updated=())

    def __call__(self, *args, **kwargs) -> str:
        for sink in reversed(_sinks.get()):
            if sink.stdin is not INHERIT:
                if sink.stdin is None: break
                prompt = args[0] if args else kwargs.get('prompt', 'Password: ' if self.password else '')
                return sink.stdin(str(prompt), self.password)
        else:
            if _default_allow_stdin: return self.fallback(*args, **kwargs)
        label = 'getpass' if self.password else 'raw_input'
        raise StdinNotImplementedError(f'{label} was called, but this frontend does not support input requests.')


class IOSink:
    'Base IO sink overriding any subset of stdout, stderr, stdin, and rich display delivery.'
    stdout = INHERIT
    stderr = INHERIT
    stdin = INHERIT
    handles_display = False

    def display(self, data: dict, metadata: dict | None = None, transient: dict | None = None,
        update: bool = False, buffers=None):
        if 'text/plain' in data: print(data['text/plain'])

    def result(self, data: dict, metadata: dict | None = None, execution_count: int | None = None):
        self.display(data, metadata)

    def clear(self, wait: bool = False): pass

    def flush(self):
        for s in (self.stdout, self.stderr):
            if s is not INHERIT and s is not None and hasattr(s, 'flush'): s.flush()


class RichOutput:
    'A single captured rich display or expression result MIME bundle.'
    def __init__(self, data, metadata=None, transient=None, update=False):
        self.data, self.metadata = data, metadata or {}
        self.transient, self.update = transient or {}, update

    def _repr_mimebundle_(self, include=None, exclude=None): return self.data, self.metadata


def _join_stream(e):
    chunks = e['chunks']
    if len(chunks) > 1: chunks[:] = [''.join(chunks)]
    return dict(type='stream', name=e['name'], text=chunks[0])


class CaptureSink(IOSink):
    'Record stream writes, rich displays, expression results, and clears in chronological order.'
    def __init__(self, *, stdout: bool = True, stderr: bool = True, display: bool = True, stdin=INHERIT):
        self._events = []
        self._pending_clear = False
        self._lock = threading.Lock()
        self.stdout = _SinkStream(self, 'stdout') if stdout else INHERIT
        self.stderr = _SinkStream(self, 'stderr') if stderr else INHERIT
        self.stdin = stdin
        self.handles_display = bool(display)

    @property
    def pending_clear(self) -> bool:
        with self._lock: return self._pending_clear

    @property
    def events(self) -> list[dict]:
        with self._lock: return [_join_stream(e) if e['type'] == 'stream' else e for e in self._events]

    def _apply_pending_clear(self):
        if self._pending_clear:
            self._events.clear()
            self._pending_clear = False

    def write_stream(self, name: str, text: str):
        if not text: return
        with self._lock:
            self._apply_pending_clear()
            if self._events and self._events[-1]['type'] == 'stream' and self._events[-1]['name'] == name:
                self._events[-1]['chunks'].append(text)
            else: self._events.append(dict(type='stream', name=name, chunks=[text]))

    def display(self, data: dict, metadata: dict | None = None, transient: dict | None = None,
        update: bool = False, buffers=None):
        with self._lock:
            self._apply_pending_clear()
            ev = dict(type='display', data=data, metadata=metadata or {}, transient=transient or {}, update=bool(update))
            if buffers is not None: ev['buffers'] = buffers
            self._events.append(ev)

    def result(self, data: dict, metadata: dict | None = None, execution_count: int | None = None):
        with self._lock:
            self._apply_pending_clear()
            self._events.append(dict(type='result', data=data, metadata=metadata or {}, execution_count=execution_count))

    def clear(self, wait: bool = False):
        with self._lock:
            if wait: self._pending_clear = True
            else:
                self._pending_clear = False
                self._events.clear()


class CapturedIO:
    'Grouped stream and rich-output views over a chronological CaptureSink.'
    def __init__(self, sink: CaptureSink): self._sink = sink

    @property
    def events(self) -> list[dict]: return self._sink.events

    def _stream(self, name: str) -> str: return ''.join(e['text'] for e in self._sink.events if e['type'] == 'stream' and e['name'] == name)

    @property
    def stdout(self) -> str: return self._stream('stdout')

    @property
    def stderr(self) -> str: return self._stream('stderr')

    @property
    def outputs(self) -> list[RichOutput]:
        return [RichOutput(e['data'], e['metadata'], e.get('transient'), e.get('update', False))
            for e in self._sink.events if e['type'] in ('display', 'result')]

    def __str__(self) -> str: return self.stdout

    def show(self):
        'Replay captured stream writes and rich displays in chronological order.'
        from .display import display
        for e in self._sink.events:
            if e['type'] == 'stream': (sys.stdout if e['name'] == 'stdout' else sys.stderr).write(e['text'])
            elif e['type'] in ('display', 'result'):
                display(e['data'], metadata=e['metadata'], transient=e.get('transient'), update=e.get('update', False), raw=True)

    __call__ = show


_null_stream = _NullStream()
_default_sink = IOSink()
_default_sink.handles_display = True
_sinks = contextvars.ContextVar('ipycore.sinks', default=())
_io_lock = threading.Lock()
_hooks_installed = False
_default_allow_stdin = True
_CHANNELS = (('stdout', sys, 'stdout', _ContextStream, 'stdout'), ('stderr', sys, 'stderr', _ContextStream, 'stderr'),
    ('stdin', builtins, 'input', _ContextStdin, False), ('stdin', getpass, 'getpass', _ContextStdin, True))


def _install_thread_hooks():
    global _hooks_installed
    if _hooks_installed: return
    with _io_lock:
        if _hooks_installed: return
        orig_start = threading.Thread.start

        def _start(thread):
            if not _sinks.get(): return orig_start(thread)
            ctx = contextvars.copy_context()
            orig_run = thread.run

            def _run(*a, **kwargs):
                try: return ctx.run(orig_run, *a, **kwargs)
                finally:
                    if getattr(thread, 'run', None) is _run: del thread.run

            thread.run = _run
            try: return orig_start(thread)
            except Exception:
                if getattr(thread, 'run', None) is _run: del thread.run
                raise

        threading.Thread.start = _start
        orig_submit = futures.ThreadPoolExecutor.submit
        interpreter_pool = getattr(futures, 'InterpreterPoolExecutor', ())

        def _submit(executor, fn, /, *args, **kwargs):
            if not _sinks.get(): return orig_submit(executor, fn, *args, **kwargs)
            # Interpreter pools serialize jobs; a Context cannot cross interpreters.
            if not isinstance(executor, interpreter_pool): fn = functools.partial(contextvars.copy_context().run, fn)
            return contextvars.Context().run(orig_submit, executor, fn, *args, **kwargs)

        futures.ThreadPoolExecutor.submit = _submit
        _hooks_installed = True


def _wrap_channel(owner, attr: str, cls, arg):
    cur = getattr(owner, attr)
    if isinstance(cur, cls) and cur._permanent: return None
    with _io_lock:
        cur = getattr(owner, attr)
        if isinstance(cur, cls):
            if cur._permanent: return None
            cur._refs += 1
            return cur
        proxy = cls(arg, cur)
        setattr(owner, attr, proxy)
        return proxy


def _unwrap_channel(owner, attr: str, proxy):
    with _io_lock:
        proxy._refs -= 1
        if proxy._refs == 0 and getattr(owner, attr) is proxy: setattr(owner, attr, proxy.fallback)


def install_io(*, allow_stdin: bool | None = None):
    'Install process-wide ContextVar proxies for stdout, stderr, stdin, and child-thread inheritance.'
    global _default_allow_stdin
    if allow_stdin is not None: _default_allow_stdin = bool(allow_stdin)
    _install_thread_hooks()
    with _io_lock:
        for _, owner, attr, cls, arg in _CHANNELS:
            cur = getattr(owner, attr)
            if isinstance(cur, cls) and cur._permanent: continue
            base = cur.fallback if isinstance(cur, cls) else cur
            setattr(owner, attr, cls(arg, base, permanent=True))


def active_display_sink() -> IOSink:
    'Return the innermost active IOSink handling display/result/clear events, or the default terminal sink.'
    for sink in reversed(_sinks.get()):
        if sink.handles_display: return sink
    return _default_sink


@contextmanager
def use_sink(sink: IOSink):
    """Push an IOSink onto the ContextVar stack for the current execution and any threads spawned while active.

    Nested capture/redirection and concurrent ipycore captures are isolated; concurrent process-global redirection (e.g. redirect_stdout in another thread) is unsupported, though exiting will not leave globals pointing at a stale proxy."""
    _install_thread_hooks()
    wrapped = []
    try:
        for attr_name, owner, attr, cls, arg in _CHANNELS:
            if getattr(sink, attr_name) is not INHERIT:
                if (proxy := _wrap_channel(owner, attr, cls, arg)) is not None: wrapped.append((owner, attr, proxy))
        tok = _sinks.set(_sinks.get() + (sink,))
        try: yield sink
        finally:
            try: sink.flush()
            finally: _sinks.reset(tok)
    finally:
        for owner, attr, proxy in reversed(wrapped): _unwrap_channel(owner, attr, proxy)


@contextmanager
def capture_output(stdout: bool = True, stderr: bool = True, display: bool = True, *, stdin=INHERIT):
    'Capture stdout, stderr, and rich display outputs in chronological order using a ContextVar sink.'
    sink = CaptureSink(stdout=stdout, stderr=stderr, display=display, stdin=stdin)
    with use_sink(sink): yield CapturedIO(sink)
