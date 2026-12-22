'Per-execution payload management for ipycore.'
# Adapted from IPython/core/payload.py (BSD-3-Clause).

__all__ = ['PayloadManager']


class PayloadManager:
    'Store execution payloads on the active execution context, replacing by source when single=True.'
    def __init__(self, shell): self.shell = shell

    def write_payload(self, data, single=True):
        if not isinstance(data, dict): raise TypeError(f'Each payload write must be a dict, got: {data!r}')
        ctx = self.shell._ctx()
        if ctx is None: raise RuntimeError('Payloads require an active execution or bound session')
        if single and 'source' in data:
            src = data['source']
            for i, pl in enumerate(ctx.payloads):
                if pl.get('source') == src:
                    ctx.payloads[i] = data
                    return
        ctx.payloads.append(data)
