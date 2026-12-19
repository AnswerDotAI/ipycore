# ipycore

Lightweight in-process `InteractiveShell` replacement for Python without requiring IPython, traitlets, or a Jupyter server.

`ipycore` brings IPython cell execution, `%` and `%%` magics, `!` shell escapes, rich display formatting, inline Matplotlib rendering, and input transformation to Python programs, notebook runners, and kernels.

## Using ipycore

Create an `InteractiveShell` to run cells with persistent namespace state across executions:

```python
from ipycore import InteractiveShell

ip = InteractiveShell()
ip.run_cell("x = 6")
r = ip.run_cell("x * 7")
r.raise_error()
assert r.result == 42
```

`run_cell` displays the result as an interactive shell would and records any exception on the returned `ExecutionResult`. Call `raise_error()` to re-raise it. For code using top-level `await`, run `await fastcore.nbio.run_cell(ip, source)` on an active event loop.

Run `%lsmagic` in a cell to list available line and cell magics (`%timeit`, `%%capture`, `%%writefile`, `%run`, `%matplotlib inline`, and others). Use `TransformerManager` from `ipycore.inputtransformer2` to translate IPython syntax to Python without executing it.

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
