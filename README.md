# ipycore

Lightweight in-process Python execution shell with composable sessions, sinks, and IPython compatibility, without requiring IPython, traitlets, or a Jupyter server.

`ipycore` brings interactive cell execution, `%` and `%%` magics, `!` shell escapes, rich display formatting, inline Matplotlib rendering, and notebook syntax transformation to Python programs, notebook runners, and kernels.

## Using ipycore

Create a `Shell` to run cells with persistent namespace state across executions:

```python
from ipycore import Shell, capture_output

sh = Shell()
with capture_output() as cap:
    sh.run('x = 6; print("hi")')
    r = sh.run('x * 7')

assert r.ok and r.value == 42
assert cap.stdout == 'hi\n'
```

`run` displays expression results as an interactive shell would and records any exception on the returned `RunResult` (`r.value`, `r.error`, `r.ok`, `r.count`, `r.traceback`). Call `r.raise_error()` to re-raise it. For code using top-level `await`, run `await sh.arun(source)` on an active event loop.

For custom hosts, `Shell(user_code=...)` wraps synchronous calls only. Override `Shell.run_awaitable` to control execution between suspension points. For example, Ipymini binds `kernmini.await_user_code` there to handle interrupts.

Run `%lsmagic` in a cell to list available line and cell magics (`%timeit`, `%%capture`, `%%writefile`, `%run`, `%matplotlib inline`, and others). Use `transform_cell`, `check_complete`, and `mask_lines` from `ipycore.transform` to translate, check, or mask notebook syntax without executing it. Call `ipycore.install()` (or `sh.install()`) when third-party libraries need `IPython.*` compatibility shims.

## Development

```bash
uv pip install -e '.[dev]'
ship-test
```

## Versioning

The version is in `[project].version` in `pyproject.toml`.
Bump it with:

```bash
ship-bump --part 2   # patch
ship-bump --part 1   # minor
ship-bump --part 0   # major
```

## Release

1) Ensure your GitHub issues are labeled (`breaking`, `enhancement`, `bug`).
2) Run:

```bash
ship-release
```

## Acknowledgements

`ipycore` is adapted from [IPython](https://github.com/ipython/ipython) and [matplotlib-inline](https://github.com/ipython/matplotlib-inline) under the BSD-3-Clause license; see `LICENSE-IPython` and `LICENSE-matplotlib-inline`.
