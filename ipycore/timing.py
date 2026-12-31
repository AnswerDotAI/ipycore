'Timer and result helpers from IPython/core/magics/execution.py.'
# Copyright (c) IPython Development Team.
# Distributed under the terms of the Modified BSD License.

import ast, sys, time, timeit

__all__ = ['TimeitResult', 'clock', 'clock2']

_DEFAULT_REPEAT = max(timeit.default_repeat, 7)

# From IPython.utils.timing: clock2 measures user and system CPU time separately on Unix.
try: from resource import getrusage, RUSAGE_SELF
except ImportError:
    clock = time.process_time
    def clock2(): return time.process_time(), 0.
else:
    def clock2(): return getrusage(RUSAGE_SELF)[:2]
    def clock(): return sum(clock2())


def _time_once(run, ns, local_ns, no_raise):
    wall, (user, system) = time.perf_counter(), clock2()
    error = out = None
    try: out = run(ns, local_ns)
    except (Exception, KeyboardInterrupt) as e:
        if isinstance(e, KeyboardInterrupt) or not no_raise: error = e
    end_user,end_sys = clock2()
    elapsed = time.perf_counter() - wall
    user,system = end_user-user,end_sys-system
    split = f'user {_format_time(user)}, sys: {_format_time(system)}, ' if sys.platform != 'win32' else ''
    print(f'CPU times: {split}total: {_format_time(user+system)}')
    print(f'Wall time: {_format_time(elapsed)}')
    if error is not None: raise error
    return out

class TimeitResult:
    """Result of `%timeit`. `all_runs` holds the duration of each run in seconds. `timings`, `best`, `worst`, `average` and `stdev` are in seconds per loop."""

    def __init__(self, loops, all_runs, compile_time, precision):
        from statistics import fmean, pstdev
        self.loops,self.all_runs = loops,all_runs
        self.compile_time,self._precision = compile_time,precision
        self.timings = ts = [dt / loops for dt in all_runs]
        self.repeat,self.best,self.worst = len(ts),min(ts),max(ts)
        self.average,self.stdev = fmean(ts),pstdev(ts)

    def __str__(self):
        def fmt(dt): return _format_time(dt, self._precision)
        def count(n, unit): return f'{n:,} {unit}' + ('' if n == 1 else 's')
        pm = _symbol('±', '+-')
        return (f'{fmt(self.average)} {pm} {fmt(self.stdev)} per loop '
                f'(mean {pm} std. dev. of {count(self.repeat, "run")}, {count(self.loops, "loop")} each)')

    def _repr_pretty_(self, p, cycle): p.text(f'<TimeitResult : {self}>')


def _compile_timer(compiler, setup_src, stmt_src, glob, timefunc=None):
    ast_setup, ast_stmt = compiler.ast_parse(setup_src), compiler.ast_parse(stmt_src)
    # A return or break might compile inside the timer but is illegal in a normal cell.
    compiler(ast_setup, '<magic-timeit-setup>', 'exec')
    compiler(ast_stmt, '<magic-timeit-stmt>', 'exec')
    # Timer(stmt=...) indents the contents of multiline string literals.
    timing_ast = ast.parse(r'''def inner(_it, _timer):
    _t0 = _timer()
    for _i in _it: pass
    return _timer() - _t0''')
    body = timing_ast.body[0].body
    if ast_stmt.body: body[1].body = ast_stmt.body
    body[:0] = ast_setup.body
    t0 = clock()
    code = compiler(timing_ast, '<magic-timeit>', 'exec')
    tc = clock() - t0
    ns = {}
    exec(code, glob, ns)
    timer = timeit.Timer(timer=timefunc or timeit.default_timer)
    timer.inner = ns['inner']
    return timer, tc


def _run_timer(timer, number, repeat, tc, precision):
    if number == 0: number,_ = timer.autorange()
    return TimeitResult(number, timer.repeat(repeat, number), tc, precision)


def _print_timeit(result):
    if result.worst > 4 * result.best and result.best > 0 and result.worst > 1e-6:
        print(f'The slowest run took {result.worst/result.best:.2f} times longer than the fastest. This could mean that an intermediate result is being cached.')
    print(result)
    if result.compile_time > 0.1: print(f'Compiler time: {_format_time(result.compile_time)}')


def _symbol(text, fallback):
    try: text.encode(getattr(sys.stdout, 'encoding', None) or 'ascii')
    except (UnicodeEncodeError, LookupError): return fallback
    return text


def _format_time(timespan, precision=3):
    if timespan >= 60:
        parts, seconds = [], int(timespan)
        for size, unit in ((86400,'d'), (3600,'h'), (60,'min'), (1,'s')):
            count, seconds = divmod(seconds, size)
            if count: parts.append(f'{count}{unit}')
        return ' '.join(parts)
    for unit in ('s', 'ms', _symbol('μs', 'us'), 'ns'):
        if timespan >= 1 or unit == 'ns': return f'{timespan:.{precision}g} {unit}'
        timespan *= 1000
