'In-memory input and output history for concurrent interactive sessions.'
# Adapted from IPython/core/history.py and IPython/core/displayhook.py (BSD-3-Clause).

import builtins, fnmatch, threading
from pathlib import Path

__all__ = ['HistoryManager']


class HistoryManager:
    'Append-ordered in-memory history separating input slots from cache_size-governed output retention.'
    def __init__(self, shell=None, cache_size=1000):
        self.shell = shell
        self.cache_size = max(0, int(cache_size)) if cache_size is not None else 1000
        self.session_number = 1
        self.input_hist_raw = ['']
        self.input_hist_parsed = ['']
        self.output_hist = {}
        self.output_hist_reprs = {}
        self._lock = threading.Lock()
        try: self.dir_hist = [Path.cwd()]
        except OSError: self.dir_hist = []
        self._i00 = self._i = self._ii = self._iii = ''
        self._ = self.__ = self.___ = ''

    def bind_user_ns(self, user_ns, user_ns_hidden):
        'Expose In/Out/_ih/_oh/_dh and recent-input aliases in user_ns and mark them hidden.'
        ns = dict(In=self.input_hist_parsed, _ih=self.input_hist_parsed, Out=self.output_hist, _oh=self.output_hist,
            _dh=self.dir_hist, _i=self._i, _ii=self._ii, _iii=self._iii)
        if self.cache_size:
            for k in ('_', '__', '___'):
                if k not in user_ns and k not in vars(builtins): ns[k] = getattr(self, k)
        user_ns.update(ns)
        user_ns_hidden.update(ns)

    def store_inputs(self, raw, parsed=None):
        'Allocate the next append-order slot for raw/parsed source and return its 1-based index.'
        if parsed is None: parsed = raw
        raw, parsed = raw.rstrip('\n'), parsed.rstrip('\n')
        with self._lock:
            self.input_hist_raw.append(raw)
            self.input_hist_parsed.append(parsed)
            slot = len(self.input_hist_raw) - 1
            self._iii, self._ii, self._i, self._i00 = self._ii, self._i, self._i00, raw
            if self.shell is not None:
                ns = self.shell.ns
                ns['_i'], ns['_ii'], ns['_iii'] = self._i, self._ii, self._iii
                ns[f'_i{slot}'] = raw
            return slot

    def _cull_cache(self):
        'Evict the oldest 20% of cached output objects once cache_size is reached.'
        if not self.output_hist: return
        n = max(1, len(self.output_hist) // 5)
        ns = self.shell.ns if self.shell is not None else None
        for slot in sorted(self.output_hist)[:n]:
            self.output_hist.pop(slot, None)
            self.output_hist_reprs.pop(slot, None)
            if ns is not None: ns.pop(f'_{slot}', None)

    def store_output(self, slot, result, repr_str=None):
        'Attach an output repr to slot, and retain result in Out/_N/_ when cache_size > 0.'
        with self._lock:
            if not self.cache_size: return
            if repr_str is not None and slot is not None: self.output_hist_reprs[slot] = repr_str
            if self.shell is None: return
            ns = self.shell.ns
            if result is self.output_hist: return
            if '_' in vars(builtins):
                if ns.get('_') is self._: del ns['_']
            elif all(ns[k] is getattr(self, k) for k in ('_', '__', '___') if k in ns):
                self.___, self.__, self._ = self.__, self._, result
                ns['_'], ns['__'], ns['___'] = self._, self.__, self.___
            if slot is not None:
                if slot not in self.output_hist and len(self.output_hist) >= self.cache_size: self._cull_cache()
                self.output_hist[slot] = result
                ns[f'_{slot}'] = result

    def _format_entry(self, slot, raw=True, output=False):
        src = self.input_hist_raw[slot] if raw else self.input_hist_parsed[slot]
        val = (src, self.output_hist_reprs.get(slot)) if output else src
        return (self.session_number, slot, val)

    def get_tail(self, n=10, raw=True, output=False, include_latest=False):
        with self._lock:
            end = len(self.input_hist_raw) - (0 if include_latest else 1)
            slots = range(1, max(1, end))
            if n is not None: slots = slots[-max(0, n):] if n > 0 else ()
            return [self._format_entry(s, raw, output) for s in slots]

    def get_range(self, session=0, start=1, stop=None, raw=True, output=False):
        with self._lock:
            if session not in (0, self.session_number): return []
            slots = range(len(self.input_hist_raw))[start:stop]
            return [self._format_entry(s, raw, output) for s in slots if s]

    def search(self, pattern='*', raw=True, search_raw=True, output=False, n=None, unique=False):
        with self._lock:
            pat = '*' if pattern is None else pattern
            src_list = self.input_hist_raw if search_raw else self.input_hist_parsed
            matched = [s for s in range(1, len(src_list)) if fnmatch.fnmatchcase(src_list[s], pat)]
            if unique:
                seen, dedup = set(), []
                for s in reversed(matched):
                    key = src_list[s]
                    if key not in seen:
                        seen.add(key)
                        dedup.append(s)
                matched = list(reversed(dedup))
            if n is not None: matched = matched[-max(0, n):] if n > 0 else []
            return [self._format_entry(s, raw, output) for s in matched]

    def reset(self):
        with self._lock:
            self.input_hist_raw[:] = ['']
            self.input_hist_parsed[:] = ['']
            self.output_hist.clear()
            self.output_hist_reprs.clear()
            self._i00 = self._i = self._ii = self._iii = ''
            self._ = self.__ = self.___ = ''
