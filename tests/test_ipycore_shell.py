'Core shell tests for Phase 1: ContextVar isolation, history/cache_size, semicolons, hooks, check_complete, display, and jety.'
# Copyright (c) Answer.AI. Apache-2.0.

import ast, asyncio, contextvars, gc, sys, threading, weakref
from base64 import b64decode
from concurrent import futures
from contextlib import contextmanager, redirect_stdout
from io import StringIO

import pytest

from ipycore import CaptureSink, CapturedIO, IOSink, RunResult, Shell, active_shell, capture_output, display, use_sink
from ipycore.display import HTML, Image, JSON, Markdown, clear_output
from ipycore.error import StdinNotImplementedError
from ipycore.io import active_display_sink
from ipycore.page import as_hook


def test_all_mode_semicolons_and_top_level_only():
    sh = Shell(interactivity='all')
    sh.run('a = 1; b = 2; π = 3').raise_error()
    cases = [
        ('a; b', ['2']),
        ('π; b', ['2']),
        ('a;\nb', ['2']),
        ('a\nb;', ['1']),
        ('(\n a +\n b\n);', []),
        ('for i in range(2): i + 10\na', ['1'])]
    for src, expected in cases:
        with capture_output() as cap: sh.run(src).raise_error()
        assert [e['data'].get('text/plain') for e in cap.events if e['type'] == 'result'] == expected


def test_guard_ast_user_code_cancel_and_system_exit(tmp_path):
    events = []
    uc_depth = 0
    @contextmanager
    def _guard_ast(shell, code_ast):
        events.append(('guard_enter', isinstance(code_ast, ast.Module)))
        if any(isinstance(n, ast.Name) and n.id == 'forbidden' for n in ast.walk(code_ast)): raise PermissionError('blocked')
        try: yield
        finally: events.append(('guard_exit',))

    @contextmanager
    def _user_code():
        nonlocal uc_depth
        uc_depth += 1
        events.append(('uc_enter',))
        try: yield
        finally:
            uc_depth -= 1
            events.append(('uc_exit',))

    wrapped_pids = []
    @contextmanager
    def _wrap_cmd(proc):
        wrapped_pids.append(proc.pid)
        yield

    sh = Shell(guard_ast=_guard_ast, user_code=_user_code, code_name=lambda raw, *_: '<custom-cell>', wrap_command=_wrap_cmd)
    # Late forbidden node rejected before side effect runs, with exception-only traceback on RunResult.
    res = sh.run('ran = True\nforbidden')
    assert isinstance(res, RunResult) and not res.ok and isinstance(res.error_before_exec, PermissionError) and 'ran' not in sh.ns
    assert res.traceback == ['PermissionError: blocked\n']
    assert sh.run('def _fn(): pass\n_fn.__code__.co_filename').value == '<custom-cell>'
    asyncio.run(sh.arun('!true')).raise_error()
    assert len(wrapped_pids) == 1

    # Direct run_cell_async fires post events once inside _run_context and user_code(); empty cells skip events.
    ev_log = []
    sh.events.register('post_execute', lambda: ev_log.append(('post_execute', sh._ctx() is not None, uc_depth > 0)))
    sh.events.register('post_run_cell', lambda r: ev_log.append(('post_run_cell', r.result)))
    assert asyncio.run(sh.run_cell_async('2 + 3')).result == 5
    assert ev_log == [('post_execute', True, True), ('post_run_cell', 5)]
    ev_log.clear()
    assert asyncio.run(sh.run_cell_async('   ')).result is None
    assert ev_log == []

    # Synchronous magics (%run, %time, custom sync), var_expand, compound async/magic blocks, display formatting,
    # and user_expressions run inside user_code(); awaits suspend outside user_code().
    seen_depth = {}
    def _sync_mag(line):
        seen_depth['sync_mag'] = uc_depth
        return 'ok'
    async def _async_mag(line):
        seen_depth['async_before'] = uc_depth
        await asyncio.sleep(0)
        seen_depth['async_after'] = uc_depth
        return f'async:{line}'
    class SlowRepr:
        def _repr_html_(self):
            seen_depth['repr'] = uc_depth
            return '<b>x</b>'
    str_calls = 0
    class TrackedErr(Exception):
        def __str__(self):
            nonlocal str_calls
            str_calls += 1
            seen_depth['err_str'] = uc_depth
            return 'tracked-err'
    class InterruptStrErr(Exception):
        def __str__(self): raise KeyboardInterrupt('str-interrupt')

    sh.register_magic_function(_sync_mag, 'line', 'smag')
    sh.register_magic_function(_async_mag, 'line', 'amag')
    sh.user_ns.update(SlowRepr=SlowRepr, TrackedErr=TrackedErr, InterruptStrErr=InterruptStrErr,
        asyncio=asyncio, check_depth=lambda k: seen_depth.__setitem__(k, uc_depth))
    script = tmp_path / 'uc_probe.py'
    script.write_text('check_depth("run")\n', encoding='utf-8')
    asyncio.run(sh.run_cell_async(f"""%smag x
%run -i "{script}"
%time check_depth("time")
if True:
    %pwd
    check_depth("compound_magic")
if True:
    await asyncio.sleep(0)
    check_depth("compound_await")
%env _IPYCORE_VAR_EXP={{check_depth("var_expand") or "v"}}
SlowRepr()""")).raise_error()
    assert asyncio.run(sh.run_cell_async('%amag hi')).result == 'async:hi'
    # Async magic with @output_can_be_silenced honors trailing semicolon after await.
    from ipycore.magic import output_can_be_silenced
    sh.register_magic_function(output_can_be_silenced(_async_mag), 'line', 'aqmag')
    assert asyncio.run(sh.run_cell_async('%aqmag hi;')).result is None
    sh.user_expressions({'probe': '(check_depth("uexpr"), SlowRepr())[1]'})
    r_err_str = sh.run('raise TrackedErr()')
    assert r_err_str.evalue == 'tracked-err' and seen_depth['err_str'] > 0 and str_calls == 1
    seen_depth.pop('err_str')
    uexpr_err = sh.user_expressions({'err': '(_ for _ in ()).throw(TrackedErr())'})
    assert uexpr_err['err']['evalue'] == 'tracked-err' and seen_depth['err_str'] > 0 and str_calls == 2
    seen_depth.pop('err_str')
    fe = sh.format_error(TrackedErr())
    assert fe['ename'] == 'TrackedErr' and fe['evalue'] == 'tracked-err' and seen_depth['err_str'] > 0 and str_calls == 3
    with pytest.raises(KeyboardInterrupt, match='str-interrupt') as ki_info: sh.run('raise InterruptStrErr()')
    assert ki_info.value.__context__ is None and isinstance(sh.last_execution_result.error, KeyboardInterrupt)
    for k in ('sync_mag', 'run', 'time', 'compound_magic', 'compound_await', 'var_expand', 'repr', 'uexpr', 'async_before', 'async_after'):
        assert seen_depth[k] > 0, (k, seen_depth)

    # Cleanup transformer printing / calling get_ipython() is captured by the supplied sink and resolves to sh.
    seen_tf = []
    def _tf_probe(lines):
        print('from-transform')
        seen_tf.append(active_shell())
        return lines
    sh.input_transformers_cleanup.append(_tf_probe)
    try:
        tf_sink = CaptureSink()
        sh.run('1 + 1', sink=tf_sink).raise_error()
        assert seen_tf == [sh] and [e['text'] for e in tf_sink.events if e['type'] == 'stream'] == ['from-transform\n']
    finally: sh.input_transformers_cleanup.pop()

    # KeyboardInterrupt inside %run or %%capture aborts the outer cell instead of being swallowed.
    ki_script = tmp_path / 'ki.py'
    ki_script.write_text('raise KeyboardInterrupt("stop")\n', encoding='utf-8')
    r_ki = sh.run_cell(f'%run "{ki_script}"\nafter_ki = 1')
    assert isinstance(r_ki.error_in_exec, KeyboardInterrupt) and 'after_ki' not in sh.user_ns
    r_cap_ki = asyncio.run(sh.run_cell_async("%%capture ki_cap\nraise KeyboardInterrupt('stop')"))
    assert not r_cap_ki.success and isinstance(r_cap_ki.error_in_exec, KeyboardInterrupt)

    # KeyboardInterrupt during transform_cell records error_before_exec and marks last_execution_succeeded False.
    sh.input_transformers_cleanup.append(lambda lines: (_ for _ in ()).throw(KeyboardInterrupt('pre')))
    try:
        r_pre = sh.run_cell('1 + 1')
        assert isinstance(r_pre.error_before_exec, KeyboardInterrupt) and not sh.last_execution_succeeded
    finally: sh.input_transformers_cleanup.pop()

    # user_code is never held across an await, and CancelledError propagates while unwinding guard_ast.
    async def run_cancel():
        started = asyncio.Event()
        gate = asyncio.Event()
        sh.user_ns.update(started=started, gate=gate, events=events)
        events.clear()
        task = asyncio.create_task(sh.run_cell_async('started.set()\nawait gate.wait()'))
        await started.wait()
        assert uc_depth == 0 and events.count(('uc_enter',)) == events.count(('uc_exit',))
        assert ('guard_enter', True) in events and ('guard_exit',) not in events
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        assert ('guard_exit',) in events and not sh.last_execution_succeeded

    asyncio.run(run_cancel())

    # Direct run_awaitable steps coroutines and custom awaitables inside user_code() while suspending outside it.
    aw_depths = []
    async def _direct_coro():
        aw_depths.append(('before', uc_depth))
        await asyncio.sleep(0)
        aw_depths.append(('after', uc_depth))
        return 7
    class _CustomAwaitable:
        def __await__(self):
            aw_depths.append(('custom', uc_depth))
            return _direct_coro().__await__()
    assert asyncio.run(sh.run_awaitable(99)) == 99
    assert asyncio.run(sh.run_awaitable(_direct_coro())) == 7
    assert asyncio.run(sh.run_awaitable(_CustomAwaitable())) == 7
    assert all(d > 0 for _, d in aw_depths) and uc_depth == 0

    # pre_execute / post_execute KeyboardInterrupt propagates instead of running the cell or being swallowed.
    def _pre_ki(): raise KeyboardInterrupt('pre-hook')
    sh.events.register('pre_execute', _pre_ki)
    try:
        with pytest.raises(KeyboardInterrupt, match='pre-hook'): sh.run_cell('ran_after_pre_ki = True')
        assert 'ran_after_pre_ki' not in sh.user_ns and not sh.last_execution_succeeded
    finally: sh.events.unregister('pre_execute', _pre_ki)
    def _post_ki(): raise KeyboardInterrupt('post-hook')
    sh.events.register('post_execute', _post_ki)
    try:
        with pytest.raises(KeyboardInterrupt, match='post-hook'): sh.run_cell('1 + 1')
        assert not sh.last_execution_succeeded
    finally: sh.events.unregister('post_execute', _post_ki)

    # SystemExit and falsy exceptions are recorded via RunResult.error and the shell keeps working.
    res = sh.run_cell('raise SystemExit(2)')
    assert isinstance(res.error, SystemExit)
    assert sh.run_cell('1 + 2').result == 3
    r_falsy = sh.run_cell('class _FalsyErr(Exception):\n    def __bool__(self): return False\nraise _FalsyErr("boom")')
    assert r_falsy.error is not None and not r_falsy.success and type(r_falsy.error).__name__ == '_FalsyErr'

    # emit_errors = False suppresses outer cell stderr while keeping result.traceback and nested/explicit output.
    emitted = []
    class KernelShell(Shell):
        def _showtraceback(self, etype, evalue, stb): emitted.append(''.join(stb))

    ksh = KernelShell(emit_errors=False)
    r_err = ksh.run('1 / 0')
    assert isinstance(r_err.error, ZeroDivisionError) and not emitted and any('ZeroDivisionError' in l for l in r_err.traceback)
    r_ue = ksh.run('%no_such_magic_xyz')
    assert r_ue.traceback == ['UsageError: Line magic function `%no_such_magic_xyz` not found.\n']
    r_cm = ksh.run('x = 1\n%%capture out\ny = 2')
    assert 'A cell magic (%%) must start the cell' in r_cm.traceback[0]
    r_se = ksh.run('1 + )')
    assert isinstance(r_se.error_before_exec, SyntaxError) and all('shell.py' not in l for l in r_se.traceback) and not emitted
    r_nest = ksh.run("get_ipython().run('1/0')\ntry: 1/0\nexcept: get_ipython().showtraceback()\n'ok'")
    assert r_nest.ok and r_nest.value == 'ok' and len(emitted) == 2 and r_nest.traceback is None


def test_single_sink_chronological_capture_threads_and_stdin():
    sh = Shell(interactivity='all')
    with capture_output() as cap:
        sh.run_cell("import sys\nprint('a', end=''); print('b')\ndisplay({'text/html': '<b>m</b>'}, raw=True)\n42\nprint('err', file=sys.stderr)").raise_error()
    assert [(e['type'], e.get('name'), e.get('text'), e.get('data')) for e in cap.events] == [
        ('stream', 'stdout', 'ab\n', None),
        ('display', None, None, {'text/html': '<b>m</b>'}),
        ('result', None, None, {'text/plain': '42'}),
        ('stream', 'stderr', 'err\n', None)]
    assert cap.stdout == 'ab\n' and cap.stderr == 'err\n' and len(cap.outputs) == 2

    # CapturedIO.show() replays events in chronological order.
    with sh.builtin_trap(), capture_output() as replay: cap.show()
    assert [(e['type'], e.get('name'), e.get('text'), e.get('data')) for e in replay.events] == [
        ('stream', 'stdout', 'ab\n', None),
        ('display', None, None, {'text/html': '<b>m</b>'}),
        ('display', None, None, {'text/plain': '42'}),
        ('stream', 'stderr', 'err\n', None)]

    # clear_output(wait=True) defers clearing until next event and exposes pending_clear; wait=False clears immediately.
    clear_sink = CaptureSink()
    cap_clear = CapturedIO(clear_sink)
    with sh.builtin_trap(), use_sink(clear_sink):
        print('old')
        assert not clear_sink.pending_clear
        clear_output(wait=True)
        assert clear_sink.pending_clear and cap_clear.stdout == 'old\n'
        print('', end='')
        assert clear_sink.pending_clear
        print('new')
        assert not clear_sink.pending_clear and cap_clear.stdout == 'new\n'
        clear_output(wait=True)
        assert clear_sink.pending_clear
        clear_output(wait=False)
        assert not clear_sink.pending_clear and cap_clear.events == []

    # Spawned threads and ThreadPoolExecutor tasks inherit the active sink, while persistent pool workers
    # start in an empty context so later completion callbacks never inherit or retain the first submitter's sink.
    with capture_output() as cap_thr:
        t = threading.Thread(target=lambda: print('from-thread'))
        t.start()
        t.join()
    assert cap_thr.stdout == 'from-thread\n'
    with futures.ThreadPoolExecutor(max_workers=1) as pool:
        s1 = CaptureSink()
        with use_sink(s1): pool.submit(lambda: print('job1')).result()
        gate, cb_done = threading.Event(), threading.Event()
        cb_sinks = []
        def _job2():
            gate.wait(5)
            print('job2')
        def _on_done(_fut):
            cb_sinks.append(active_display_sink())
            print('cb-out')
            cb_done.set()
        with capture_output() as cap2:
            fut = pool.submit(_job2)
            fut.add_done_callback(_on_done)
            gate.set()
            fut.result()
            assert cb_done.wait(5)
        assert [e['text'] for e in s1.events] == ['job1\n'] and cap2.stdout == 'job2\n'
        assert cb_sinks and cb_sinks[0] is not s1
        s1_ref = weakref.ref(s1)
        del s1, cb_sinks, fut
        gc.collect()
        assert s1_ref() is None

    if hasattr(futures, 'InterpreterPoolExecutor'):
        with capture_output(), futures.InterpreterPoolExecutor(1) as pool: assert pool.submit(abs, -1).result() == 1

    # Outside an active sink, Thread and ThreadPoolExecutor do not inherit unrelated ContextVars.
    unrelated = contextvars.ContextVar('unrelated_test_var', default='default')
    tok = unrelated.set('outer')
    seen_outside = []
    try:
        t_out = threading.Thread(target=lambda: seen_outside.append(unrelated.get()))
        t_out.start()
        t_out.join()
        with futures.ThreadPoolExecutor(max_workers=1) as pool_out: seen_outside.append(pool_out.submit(unrelated.get).result())
    finally: unrelated.reset(tok)
    assert seen_outside == ['default', 'default']

    # Stdin sink overrides (custom callback, explicit deny, and nested inheritance).
    class _StdinSink(IOSink):
        def __init__(self, stdin): self.stdin = stdin
    with use_sink(_StdinSink(lambda p, pw: f'{p}:{pw}')):
        assert input('q?') == 'q?:False'
        with capture_output() as cap_in:
            assert input('nested?') == 'nested?:False'
            print('captured')
        assert cap_in.stdout == 'captured\n'
    with capture_output(stdin=None):
        with pytest.raises(StdinNotImplementedError): input('blocked')

    # Nested capture_output inside contextlib.redirect_stdout (inside an outer capture_output) captures cleanly and restores buf.
    buf = StringIO()
    with capture_output() as outer_cap:
        print('outer-before')
        with redirect_stdout(buf):
            print('buf-before')
            with capture_output(display=False) as inner_cap: print('inner-only')
            print('buf-after')
        print('outer-after')
    assert outer_cap.stdout == 'outer-before\nouter-after\n'
    assert buf.getvalue() == 'buf-before\nbuf-after\n'
    assert inner_cap.stdout == 'inner-only\n'

    # Concurrent uninstalled capture_output: simultaneous writes isolate and first exit does not unwrap second capture.
    orig_out = sys.stdout
    c1_in, c2_in, c1_done = threading.Event(), threading.Event(), threading.Event()
    got_c = {}
    def _w_c1():
        with capture_output() as cap:
            c1_in.set()
            c2_in.wait(5)
            print('c1')
        got_c['c1'] = cap.stdout
        c1_done.set()
    def _w_c2():
        c1_in.wait(5)
        with capture_output() as cap:
            print('c2-during')
            c2_in.set()
            c1_done.wait(5)
            print('c2-after-c1')
        got_c['c2'] = cap.stdout
    tc1, tc2 = threading.Thread(target=_w_c1), threading.Thread(target=_w_c2)
    for t in (tc1, tc2): t.start()
    for t in (tc1, tc2): t.join()
    assert got_c == {'c1': 'c1\n', 'c2': 'c2-during\nc2-after-c1\n'} and sys.stdout is orig_out

    # Standalone raw display (active_shell() is None) still supports display_id, update validation, and clear=True.
    assert active_shell() is None
    with capture_output() as raw_cap:
        print('before-clear')
        h = display({'text/plain': 'v1'}, raw=True, display_id=True, clear=True)
        h.update({'text/plain': 'v2'}, raw=True)
        with pytest.raises(TypeError, match='display_id'): display({'text/plain': 'bad'}, raw=True, update=True)
    assert [(e['data'], e['transient'], e['update']) for e in raw_cap.events] == [
        ({'text/plain': 'v1'}, {'display_id': h.display_id}, False),
        ({'text/plain': 'v2'}, {'display_id': h.display_id}, True)]

    # silent=True suppresses expression results while still letting explicit display() publish to capture_output.
    sh.user_ns['HTML'] = HTML
    with capture_output() as cap_silent: r_silent = asyncio.run(sh.run_cell_async("display(HTML('<b>hi</b>')); 5", silent=True))
    assert r_silent.result is None
    assert len(cap_silent.outputs) == 1 and cap_silent.outputs[0].data.get('text/html') == '<b>hi</b>'


def test_concurrent_subshell_context_isolation_and_native_async_capture():
    sh = Shell()
    s1, s2 = sh.default_session, sh.new_session()

    async def scenario():
        gate = asyncio.Event()
        sh.ns['gate'] = gate
        sh.ns['asyncio'] = asyncio

        async def run_s1():
            with s1.bind(count=1) as ctx:
                r = await sh.arun("get_ipython().set_next_input('p1')\nget_ipython().set_next_input('p2')\nawait gate.wait()\n10", store_history=True)
                return r, list(ctx.payloads)

        async def run_s2():
            with s2.bind(count=1) as ctx:
                r = await sh.arun("%%capture cap\nprint('inside')\nawait asyncio.sleep(0.01)\n20", store_history=True)
                pm = sh.payload_manager
                pm.write_payload({'source': 'a'}, single=False)
                pm.write_payload({'source': 'b'}, single=False)
                gate.set()
                return r, list(ctx.payloads)

        (r1, p1), (r2, p2) = await asyncio.gather(run_s1(), run_s2())
        assert r1.count == 1 and r2.count == 1
        assert r1.value == 10 and s1.last_result is r1 and s2.last_result is r2
        assert [p['text'] for p in p1] == ['p2']
        assert [p['source'] for p in p2] == ['a', 'b']
        assert sh.ns['cap'].stdout == 'inside\n'
        assert sh.ns['cap'].outputs[0].data['text/plain'] == '20'
        # Shared append-ordered history got 2 distinct slots despite both sessions using wire count 1.
        tail = sh.history('tail', n=10, raw=True, include_latest=True)
        assert [slot for _, slot, _ in tail] == [1, 2]

        # Nested store_history=True inside a kernel session must not advance session.execution_count,
        # and active-session arun() stays inside s2 rather than jumping to default_session.
        with s1.bind(count=5): r_s1 = await sh.arun("get_ipython().run('nested_v = 1', store_history=True)", store_history=True)
        assert s1.execution_count == 5
        with s2.bind():
            inner = await sh.arun("await get_ipython().arun('99')", store_history=False)
            assert active_shell() is sh and s2.last_result is inner and s1.last_result is r_s1
        with s2.bind(): assert active_shell() is sh and sh.execution_count == 1 and sh.last_execution_result is inner
        sh.execution_count = 99
        assert sh.execution_count == 99 and s1.execution_count == 99

    asyncio.run(scenario())


def test_history_queries_and_cache_size_zero():
    sh = Shell()
    sh.run('a = 1\na', store_history=True).raise_error()
    sh.run('b = 2\nb', store_history=True).raise_error()
    sh.run('a = 1\na', store_history=True).raise_error()
    hm = sh.history_manager
    assert sh.ns['In'][1:] == ['a = 1\na', 'b = 2\nb', 'a = 1\na']
    assert sh.ns['Out'] == {1: 1, 2: 2, 3: 1}
    assert 'In' in sh.user_ns_hidden and 'Out' in sh.user_ns_hidden
    assert [s for _, s, _ in sh.history('tail', n=2, include_latest=False)] == [1, 2]
    assert [s for _, s, _ in sh.history('range', session=0, start=2, stop=3)] == [2]
    assert sh.history('tail', n=1, raw=True, output=True, include_latest=True) == [(1, 3, ('a = 1\na', '1'))]
    assert [s for _, s, _ in sh.history('search', pattern='a = *', unique=True)] == [3]
    hm.reset()
    assert sh.history('tail', n=10, include_latest=True) == []

    # Nested standalone store_history=True cells get distinct monotonic counts and never rewind execution_count.
    sh_nest = Shell()
    r_outer = sh_nest.run("r1 = get_ipython().run('10', store_history=True)\nr2 = get_ipython().run('20', store_history=True)\n(get_ipython().execution_count, r1.count, r2.count)", store_history=True)
    assert r_outer.value == (1, 2, 3) and r_outer.count == 1 and sh_nest.execution_count == 4

    # store_history=False must not evict entries from a full output cache.
    sh5 = Shell(cache_size=5)
    for i in range(5): sh5.run(f'{i}', store_history=True).raise_error()
    assert len(sh5.ns['Out']) == 5
    sh5.run('999', store_history=False).raise_error()
    assert len(sh5.ns['Out']) == 5

    # cache_size=0 preserves counts and In without retaining large output objects.
    sh0 = Shell(cache_size=0)
    class Box: pass
    sh0.ns['Box'] = Box
    sh0.run('Box()', store_history=True).raise_error()
    ref = weakref.ref(sh0.last_execution_result.value)
    sh0.run('1', store_history=True).raise_error()
    gc.collect()
    assert sh0.execution_count == 3 and len(sh0.ns['In']) == 3
    assert sh0.ns['Out'] == {} and sh0.history_manager.output_hist_reprs == {} and ref() is None


def test_user_vars_format_metadata_and_register_magic():
    sh = Shell(ns={'supplied': 'orig'})
    assert 'supplied' not in sh.user_vars()
    sh.run('supplied = "reassigned"; count = 3; _priv = 9').raise_error()
    assert sh.user_vars() == {'supplied': 'reassigned', 'count': 3}
    assert sh.user_vars('int') == {'count': 3}

    class Base:
        full = True
        def _repr_html_(self): return '<p>base</p>'
    class Child(Base): pass
    sh.register_metadata(object, lambda obj, data, meta: {**meta, 'full': True} if getattr(obj, 'full', False) else meta)
    sh.register_metadata(f'{Child.__module__}.{Child.__qualname__}', {'text/html': {'prose': True}})
    sh.register_formatter('text/plain', f'{Child.__module__}.{Child.__qualname__}', lambda obj, p, cycle: p.text('<Child>'))
    data, meta = sh.format(Child())
    assert data['text/plain'] == '<Child>' and data['text/html'] == '<p>base</p>'
    assert meta == {'full': True, 'text/html': {'prose': True}}
    sh.register_formatter('text/plain', f'{Child.__module__}.{Child.__qualname__}', None)
    assert sh.format(Child())[0]['text/plain'] != '<Child>'

    class _BadFmt:
        def _repr_html_(self): raise RuntimeError('fmt-boom')
    seen_tb = []
    sh.showtraceback = lambda *a, **kw: seen_tb.append(True)
    with sh.default_session.bind(): sh.format(_BadFmt())
    assert seen_tb == [True]

    from ipycore.magic import no_var_expand, output_can_be_silenced
    class _Helper:
        @no_var_expand
        @output_can_be_silenced
        def echo_raw(self, line): return line
        def echo(self, line): return line
    helper = _Helper()
    sh.ns['val'] = 'X'
    sh.register_magic(helper.echo_raw, 'line')
    assert sh.run('%echo_raw $val').value == '$val'
    assert sh.run('%echo_raw $val;').value is None
    sh.register_magic(helper.echo, 'line', 'echo_raw')
    assert sh.run('%echo_raw $val;').value == 'X;'


def test_user_expressions_and_check_complete():
    sh = Shell()
    sh.ex('x = 41')
    exprs = sh.user_expressions(dict(ok='x + 1', bad='1 / 0', ip='get_ipython() is not None'))
    assert exprs['ok']['status'] == 'ok' and exprs['ok']['data']['text/plain'] == '42'
    assert exprs['bad']['status'] == 'error' and exprs['bad']['ename'] == 'ZeroDivisionError'
    assert exprs['ip']['status'] == 'ok' and exprs['ip']['data']['text/plain'] == 'True'

    assert sh.check_complete('1 + 1') == ('complete', None)
    assert sh.check_complete(r'x = r"\d"') == ('complete', None)
    assert sh.check_complete('await f()') == ('complete', None)
    assert sh.check_complete('for i in range(2):') == ('incomplete', 4)
    assert sh.check_complete('(\n1') == ('incomplete', 0)
    assert sh.check_complete('%%bash\necho hi') == ('incomplete', 0)
    assert sh.check_complete('%%bash\necho hi\n\n') == ('complete', None)
    assert sh.check_complete('%%bash?') == ('complete', None)
    assert sh.check_complete('# c\n%%bash?') == ('complete', None)
    assert sh.check_complete('# lead comment\n%%bash\necho hi') == ('incomplete', 0)
    assert sh.check_complete('# lead comment\n%%bash\necho hi\n\n') == ('complete', None)
    assert sh.check_complete('1 + )') == ('invalid', None)
    assert sh.check_complete('!echo hi') == ('complete', None)
    assert sh.check_complete('def f():\n    !echo hi\n') == ('invalid', None)
    # check_complete uses a fresh compiler per query (no __future__ flag leakage) and transform_cell preserves leading lines.
    assert sh.check_complete('from __future__ import barry_as_FLUFL\n1 <> 2') == ('complete', None)
    assert sh.check_complete('1 <> 2') == ('invalid', None)
    assert sh.transform_cell('\n# lead\nx = 1') == '\n# lead\nx = 1\n'
    assert sh.transform_cell('\n# lead\n%%capture c\nprint(1)') == "\n# lead\nget_ipython().run_cell_magic('capture', 'c', 'print(1)\\n')\n"


def test_display_objects_literal_paths_and_reload(tmp_path):
    p = tmp_path / 'note.md'
    p.write_text('v1')
    long_txt = 'x' * 80
    assert repr(Markdown(long_txt)) == f'Markdown({long_txt})'
    assert Markdown(str(p)).data == str(p) and Markdown(p).data == str(p)
    assert Markdown('https://example.invalid').data == 'https://example.invalid'
    md = Markdown(filename=p)
    assert md.data == 'v1'
    p.write_text('v2')
    md.reload()
    assert md.data == 'v2'

    # display() must not mutate caller transient dict or JSON.metadata in place.
    sh = Shell()
    jobj = JSON({'a': 1}, metadata={'tag': 'orig'})
    tr = {'custom': 1}
    with sh.builtin_trap(): display(jobj, metadata={'application/json': {'extra': 2}}, transient=tr, display_id=True)
    assert tr == {'custom': 1} and 'extra' not in jobj.metadata

    png = b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABAQMAAAAl21bKAAAAA1BMVEUAAACnej3aAAAAAWJLR0QAiAUdSAAAAAlwSFlzAAALEwAACxMBAJqcGAAAAAd0SU1FB94BCRQnOqNu0b4AAAAKSURBVAjXY2AAAAACAAHiIbwzAAAAAElFTkSuQmCC')
    img_path = tmp_path / 'dot.png'
    img_path.write_bytes(png)
    img = Image(filename=img_path)
    assert 'image/png' in img._repr_mimebundle_()[0]
    url_img = Image(url='https://example.invalid/a.png', width=10, alt='dot')
    assert not url_img.embed and 'src="https://example.invalid/a.png"' in url_img._repr_html_()


def test_completions_paths_magics_and_pager_hook(tmp_path, monkeypatch):
    (tmp_path / 'alpha.txt').write_text('hi')
    (tmp_path / "subdir's data").mkdir()
    monkeypatch.chdir(tmp_path)

    sh = Shell()
    assert sh._completer is None  # Lazy until first Python completion/inspection.

    magics = sh.complete('%ls')
    assert [m.text for m in magics] == ['%lsmagic'] and magics[0].type == 'magic'
    mid_mag = sh.complete('%timeit 1+1', cursor_pos=3)
    assert [m.text for m in mid_mag] == ['%time', '%timeit'] and all((m.start, m.end) == (0, 7) for m in mid_mag)
    assert [m.text for m in sh.complete('    x = %ls')] == ['%lsmagic']
    assert sh.complete('url = "http://x?a=%t') == []
    assert sh._completer is None  # Magic completion does not create jety.Completer.

    cmagics = sh.complete('%%cap')
    assert [m.text for m in cmagics] == ['%%capture']
    assert [m.text for m in sh.complete('# comment\n%%cap')] == ['%%capture']
    assert [m.text for m in sh.complete('    %%cap')] == ['%%capture']
    assert [m.text for m in sh.complete('    # comment\n    %%cap')] == ['%%capture']
    assert not any(m.type == 'magic' for m in sh.complete('x = 1\n    %%cap'))
    assert not any(m.type == 'magic' for m in sh.complete('x = %%cap'))

    (tmp_path / 'data').mkdir()
    (tmp_path / 'data' / 'dense.csv').write_text('1')
    paths = sh.complete('see ./')
    assert [(p.text, p.type) for p in paths] == [('data/', 'folder'), ("subdir's data/", 'folder'), ('alpha.txt', 'path')]
    qpaths = sh.complete("open('al")
    assert [(p.text, p.type) for p in qpaths] == [('alpha.txt', 'path')]
    assert [(p.text, p.type) for p in sh.complete('"don\'t", open(\'al')] == [('alpha.txt', 'path')]
    mid = sh.complete("open('al|pha.txt')".replace('|', ''), cursor_pos=8)
    assert len(mid) == 1 and mid[0].text == 'alpha.txt' and (mid[0].start, mid[0].end) == (6, 15)
    folder, = sh.complete('%cd su')
    assert folder.type == 'folder'
    assert [(p.text, p.type) for p in sh.complete('%run data/de')] == [('dense.csv', 'path')]
    assert [(p.text, p.type) for p in sh.complete('!ls data/de')] == [('dense.csv', 'path')]

    # Division (including data/den when data/ exists and f-string expressions) must not trigger filesystem completion.
    sh.user_ns.update(alpha=10, denominator=5)
    assert not any(m.type in ('path', 'folder') for m in sh.complete('x = a /'))
    assert any(m.text == 'alpha' for m in sh.complete('x = a /al'))
    assert any(m.text == 'alpha' for m in sh.complete("f'{x/al"))
    div_hits = sh.complete('total = data/den')
    assert any(m.text == 'denominator' for m in div_hits) and not any(m.type in ('path', 'folder') for m in div_hits)
    assert not any(m.type in ('path', 'folder') for m in sh.complete('total = data/'))

    # Mid-word & assignment magic inspect; bare names must not leak magic docs in inspect().
    tinfo = sh.inspect('%timeit 1+1', cursor_pos=4)
    assert tinfo.signatures and tinfo.signatures[0].label.startswith('%timeit(')
    ainfo = sh.inspect('x = %timeit 1+1', cursor_pos=8)
    assert ainfo.signatures and ainfo.signatures[0].label.startswith('%timeit(')
    assert not sh.inspect('config').text and not sh.inspect('config').signatures
    binfo = sh.inspect('%%bash', detail_level=1)
    assert 'def _script' in binfo.text

    # Leading comment before cell magic and %cd dir_hist / OSError handling.
    sh.run_cell("# lead comment\n%%capture c_out\nprint('comment-magic')").raise_error()
    assert sh.user_ns['c_out'].stdout == 'comment-magic\n'
    sh.run_cell('%cd -q ' + folder.text).raise_error()
    assert sh.history_manager.dir_hist[-1] == (tmp_path / "subdir's data").resolve()
    sh.run_cell('%cd -q ..').raise_error()

    sh.user_ns['d'] = {'alpha_key': 1}
    dkeys = sh.complete("d['al")
    assert any('alpha_key' in m.text for m in dkeys) and sh._completer is not None

    # show_in_pager hook honoured by ? help; default publishes inline display_data.
    paged = []
    sh.set_hook('show_in_pager', as_hook(lambda data, **kw: paged.append(data)), 90)
    sh.run_cell('len?').raise_error()
    assert paged and 'number of items' in paged[0].lower()
