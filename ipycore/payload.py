'Per-execution payload management for ipycore.'
# Adapted from IPython/core/payload.py (BSD-3-Clause).

__all__ = ['PayloadManager']


class PayloadManager:
    'Store execution payloads on the active execution context, replacing by source when single=True.'
    def __init__(self, shell=None):
        self.shell = shell
        self._fallback = []

    @property
    def _payload(self):
        ctx = self.shell._ctx() if self.shell is not None else None
        return ctx.payloads if ctx is not None else self._fallback

    def write_payload(self, data, single=True):
        if not isinstance(data, dict): raise TypeError(f'Each payload write must be a dict, got: {data!r}')
        payloads = self._payload
        if single and 'source' in data:
            src = data['source']
            for i, pl in enumerate(payloads):
                if pl.get('source') == src:
                    payloads[i] = data
                    return
        payloads.append(data)

    def read_payload(self): return self._payload

    def clear_payload(self): self._payload.clear()
