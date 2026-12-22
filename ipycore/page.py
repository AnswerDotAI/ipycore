'Inline paging helpers compatible with IPython.core.page.'
# Adapted from IPython/core/page.py (BSD-3-Clause).

from .display import display

__all__ = ['display_page', 'as_hook', 'page']


def display_page(strng, start=0, screen_lines=25):
    'Display text from `start` or a complete MIME bundle. Inline display ignores `screen_lines`.'
    if not isinstance(strng, dict):
        if start: strng = '\n'.join(strng.splitlines()[start:])
        strng = {'text/plain': strng}
    display(strng, raw=True)


def as_hook(page_func):
    'Wrap a pager function to strip the leading shell argument when registered as a hook.'
    return lambda self, *args, **kwargs: page_func(*args, **kwargs)


def page(data, start=0, screen_lines=0, pager_cmd=None):
    'Use the active pager. Without a shell, display inline.'
    from .shell import active_shell
    ip = active_shell()
    show = ip.hooks.show_in_pager if ip is not None else display_page
    show(data, start=max(0, start), screen_lines=screen_lines)
