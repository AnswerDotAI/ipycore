"Magics adapted from IPython's test_magic, test_text and test_oinspect."
# Copyright (c) IPython Development Team. BSD-3-Clause.
import asyncio, os, shutil, signal, time, pytest
from contextlib import suppress
from ipycore import Shell, capture_output


def test_timeit_in_cell_namespace(ip):
    ip.run_cell("label = 'not expanded'\nseen = []\ndef record(value): seen.append(value)").raise_error()
    res = ip.run_cell("res = %timeit -n2 -r2 -q -o record('  {label}  ')")
    res.raise_error()
    assert res.result is None
    timing = ip.user_ns['res']
    assert (timing.loops, len(timing.timings)) == (2, 2)
    assert ip.user_ns['seen'] == ['  {label}  '] * 4
    res = ip.run_cell("%%timeit -n2 -r3 -q count = len(seen)\nrecord(count)")
    res.raise_error()
    assert res.result is None
    assert ip.user_ns['seen'][4:] == [4, 4, 6, 6, 8, 8]


def test_timeit_save(ip, capsys):
    assert ip.run_line_magic('timeit', '-n10 -r10 -t -p1 -v wall 1') is None
    wall = ip.user_ns['wall']
    assert wall._precision == 1 and str(wall) in capsys.readouterr().out
    assert ip.run_cell_magic('timeit', '-n1 -r1 -c -q -o -v cpu', 'pass') is ip.user_ns['cpu']


def test_time_multiline_and_local_scope(capsys):
    ip = Shell()
    ip.run_cell("def twice(word):\n    %time print(word * 2)\ntwice('hi')").raise_error()
    assert 'hihi' in capsys.readouterr().out
    assert ip.run_cell('%%time\nsubtotal = 8\nsubtotal + 1').result == 9

    async def divide(n):
        await asyncio.sleep(0)
        print(f'divisor: {n}')
        return 12 // n
    ip.ns['divide'] = divide
    capsys.readouterr()
    r = asyncio.run(ip.arun(r'''%%time
n = await divide(2)
await divide(n);'''))
    assert r.ok and r.value is None
    out = capsys.readouterr().out
    assert out.index('divisor: 6') < out.index('Wall time:')
    assert asyncio.run(ip.arun('%time await divide(0) --no-raise-error')).ok


def test_magic_arguments_expand_but_bodies_do_not():
    ip = Shell()
    def parts(line, cell=None, *, local_ns): return (line, cell, local_ns['words'][0])
    parts.needs_local_scope = True
    ip.register_magic_function(parts, 'line_cell')
    ip.run_cell("words = ['zero', 'one', 'two']").raise_error()
    assert ip.run_cell('%parts $words {words[1:]}').result == ("['zero', 'one', 'two'] ['one', 'two']", None, 'zero')
    assert ip.run_cell('%%parts {words[0]}\n$words\n{words[1]}').result == ('zero', '$words\n{words[1]}\n', 'zero')
    assert ip.run_cell_magic('parts', 'from Python', 'body') == ('from Python', 'body', 'zero')


def test_help_finds_docs_and_source_on_a_method(capsys):
    ip = Shell()
    ip.run_cell("class Numbers:\n    def twice(self, value):\n        'Double a value.'\n        return 2 * value").raise_error()
    ip.run_cell('Numbers.twice?').raise_error()
    assert 'Double a value.' in capsys.readouterr().out
    ip.run_cell('Numbers.twice??').raise_error()
    assert 'return 2 * value' in capsys.readouterr().out


def test_capture_shell_output():
    ip = Shell()
    ip.run_cell("prefix = 'answer'").raise_error()
    asyncio.run(ip.run_cell_async("%%capture cap\nitems = !echo {prefix} 42\n!echo done\nitems.s")).raise_error()
    captured = ip.user_ns['cap']
    assert captured.stdout == 'done\n'
    assert captured.outputs[0].data['text/plain'] == "'answer 42'"


@pytest.mark.skipif(os.name != 'posix' or not shutil.which('bash'), reason='requires bash on POSIX')
def test_shell_escapes_use_preferred_shell(ip, monkeypatch, capsys):
    bash = shutil.which('bash')
    monkeypatch.setenv('SHELL', bash)
    asyncio.run(ip.run_cell_async('!echo "$$0"')).raise_error()
    assert capsys.readouterr().out.strip() == bash
    assert asyncio.run(ip.run_cell_async(r'''!!echo "$$0"; printf '\377' ''')).result == [bash, '\ufffd']


def test_ls_magic(ip):
    lsmagic = ip.run_line_magic('lsmagic','')
    assert isinstance(lsmagic, str)
    assert 'Available line magics:' in lsmagic and 'Available cell magics:' in lsmagic
    registered = ip.run_line_magic('lsmagic','--json')
    assert sorted(registered) == ['cell', 'line'] and 'lsmagic' in registered['line'] and 'capture' in registered['cell']


@pytest.mark.skipif(os.name != 'posix' or not shutil.which('bash'), reason='POSIX bash commands')
def test_bash_utf8_streaming_and_process_group_cleanup():
    sh = Shell()
    with pytest.raises(RuntimeError, match='Cell suspended'): sh.run('!true')
    # Shell escapes emit `await` directly so sync functions fail fast while explicit create_task(get_ipython().system(...)) stays untouched.
    assert isinstance(sh.run('def _sync():\n    !true').error_before_exec, SyntaxError)

    async def _checks():
        await sh.arun('import asyncio\nawait asyncio.create_task(get_ipython().system("true"))')
        assert sh.last_execution_succeeded and sh.ns['_exit_code'] == 0
        with capture_output() as cap: (await sh.arun('%%bash\nprintf "café€\\n"\nprintf "err-π\\n" >&2')).raise_error()
        assert cap.stdout == 'café€\n' and cap.stderr == 'err-π\n'

        async def _wait_gone(pid, label):
            end = time.monotonic() + 5
            while True:
                try: os.kill(pid, 0)
                except ProcessLookupError: return
                assert time.monotonic() < end, f'timed out waiting for {label}'
                await asyncio.sleep(0.01)

        # Interrupting a %%bash cell whose leader exited while a background child still holds pipes kills the child.
        child_pid = None
        try:
            with capture_output() as cap:
                task = asyncio.create_task(sh.arun('%%bash\nsleep 300 &\necho $$ $!\n'))
                deadline = time.monotonic() + 5
                while '\n' not in cap.stdout:
                    assert time.monotonic() < deadline, 'timed out waiting for child pid'
                    await asyncio.sleep(0.01)
                leader_pid, child_pid = map(int, cap.stdout.splitlines()[0].split())
                os.kill(child_pid, 0)
                await _wait_gone(leader_pid, 'bash leader to exit')
                task.cancel()
                with pytest.raises(asyncio.CancelledError): await task
            await _wait_gone(child_pid, 'child to be reaped')
        finally:
            if child_pid is not None:
                with suppress(ProcessLookupError): os.kill(child_pid, signal.SIGKILL)

    asyncio.run(_checks())
