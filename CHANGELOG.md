# Release notes

<!-- do not remove -->

## 0.1.15

### Bug Fixes

- Time asynchronous code through completion in %time and %%time ([#16](https://github.com/AnswerDotAI/ipycore/pull/16)), thanks to [@jph00](https://github.com/jph00)


## 0.1.14

### Bug Fixes

- Show all regex flags when pretty-printing compiled patterns ([#15](https://github.com/AnswerDotAI/ipycore/pull/15)), thanks to [@jph00](https://github.com/jph00)


## 0.1.13

### New Features

- Use the same cell source for execution, history and output suppression ([#14](https://github.com/AnswerDotAI/ipycore/pull/14)), thanks to [@jph00](https://github.com/jph00)


## 0.1.12

### Breaking Changes

- Pass wildcard arguments literally to %run and let hosts control async interrupts ([#13](https://github.com/AnswerDotAI/ipycore/pull/13)), thanks to [@jph00](https://github.com/jph00)


## 0.1.11

### Bug Fixes

- Preserve Python literals in %time and binary buffers in captured displays ([#12](https://github.com/AnswerDotAI/ipycore/pull/12)), thanks to [@jph00](https://github.com/jph00)


## 0.1.10

### New Features

- Expose Jupyter error details on execution results ([#11](https://github.com/AnswerDotAI/ipycore/pull/11)), thanks to [@jph00](https://github.com/jph00)


## 0.1.9

### New Features

- Accept cell metadata in synchronous shell execution ([#10](https://github.com/AnswerDotAI/ipycore/pull/10)), thanks to [@jph00](https://github.com/jph00)


## 0.1.8

### New Features

- Skip Context wrapping for InterpreterPoolExecutor and use fastcore `display_signature` ([#9](https://github.com/AnswerDotAI/ipycore/issues/9))


## 0.1.7

### Bug Fixes

- Restore module names after failed reloads and escape directory completions ([#8](https://github.com/AnswerDotAI/ipycore/pull/8)), thanks to [@jph00](https://github.com/jph00)


## 0.1.6

### Bug Fixes

- Report formatter failures as cell errors and exclude reporting from %time ([#7](https://github.com/AnswerDotAI/ipycore/pull/7)), thanks to [@jph00](https://github.com/jph00)


## 0.1.5

### Bug Fixes

- Fix path completion in Python strings and pretty-printing of proxies ([#6](https://github.com/AnswerDotAI/ipycore/pull/6)), thanks to [@jph00](https://github.com/jph00)


## 0.1.4

### New Features

- Simplify magic registration, shell commands and %timeit ([#5](https://github.com/AnswerDotAI/ipycore/pull/5)), thanks to [@jph00](https://github.com/jph00)


## 0.1.3

### Bug Fixes

- Fix pretty-printing and shell compatibility ([#4](https://github.com/AnswerDotAI/ipycore/pull/4)), thanks to [@jph00](https://github.com/jph00)


## 0.1.2

### Bug Fixes

- Fix Unicode source positions in semicolon suppression and bound %whos previews ([#3](https://github.com/AnswerDotAI/ipycore/pull/3)), thanks to [@jph00](https://github.com/jph00)


## 0.1.1

### Breaking Changes

- Introduce native Shell, Session, RunResult, and transform APIs with IPython compatibility ([#2](https://github.com/AnswerDotAI/ipycore/pull/2)), thanks to [@jph00](https://github.com/jph00)


## 0.1.0

### New Features

- Implement standalone InteractiveShell with ContextVar IO, magics, autoreload, and jety ([#1](https://github.com/AnswerDotAI/ipycore/pull/1)), thanks to [@jph00](https://github.com/jph00)
