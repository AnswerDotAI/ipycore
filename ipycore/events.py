"IPython's execution callbacks."
# Copyright (c) IPython Development Team. BSD-3-Clause.

from contextlib import nullcontext

__all__ = ['EventManager']


class EventManager:
    def __init__(self, shell):
        self.shell = shell
        self.callbacks = {name: [] for name in ('pre_execute', 'pre_run_cell', 'post_execute', 'post_run_cell')}

    def register(self, event, function):
        if not callable(function): raise TypeError(f'Need a callable, got {function!r}')
        if function not in self.callbacks[event]: self.callbacks[event].append(function)

    def unregister(self, event, function): self.callbacks[event].remove(function)

    def trigger(self, event, *args, **kwargs):
        cbs = self.callbacks[event][:]
        if not cbs: return
        trap = self.shell.builtin_trap() if self.shell is not None else nullcontext()
        user_code = self.shell.user_code if self.shell is not None else nullcontext
        with trap:
            for func in cbs:
                try:
                    with user_code(): func(*args, **kwargs)
                except (Exception, KeyboardInterrupt):
                    print(f'Error in callback {func} (for {event}):')
                    if self.shell is not None: self.shell.showtraceback()
