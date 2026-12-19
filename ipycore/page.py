'Inline paging helpers compatible with IPython.core.page.'
# Adapted from IPython/core/page.py (BSD-3-Clause).

from .display import display
from .error import TryNext

__all__ = ['display_page', 'as_hook', 'page']


def display_page(strng, start=0, screen_lines=25):
    'Display content inline via display_data without terminal paging.'
    if isinstance(strng, dict): data = strng
    else:
        if start: strng = '\n'.join(strng.splitlines()[start:])
        data = {'text/plain': strng}
    display(data, raw=True)


def as_hook(page_func):
    'Wrap a pager function to strip the leading shell argument when registered as a hook.'
    return lambda self, *args, **kwargs: page_func(*args, **kwargs)


def page(data, start=0, screen_lines=0, pager_cmd=None):
    'Dispatch content through the active shell show_in_pager hook, falling back to inline display_page.'
    from .interactiveshell import get_ipython
    start = max(0, start)
    ip = get_ipython()
    if ip is not None:
        hook = getattr(getattr(ip, 'hooks', None), 'show_in_pager', None)
        if hook is not None:
            try:
                hook(data, start=start, screen_lines=screen_lines)
                return
            except TryNext: pass
    display_page(data, start=start, screen_lines=screen_lines)
