"""Read-only backup and comparison of retentive (latched) device values.

Ranges come from the decoded parameter header. Addresses use the legacy
programming-port device map. Only D0..D127 and M0..M255 are qualified by
hardware readback in this project; every other address is reported as
``unverified_map`` until a bench comparison qualifies it.
"""
import json

from .params import decode_parameters

# kind: base address, bytes per element (0 = bit), highest mapped number,
# qualified upper bound (inclusive) or -1.
MAP = {
    'D': (0x1000, 2, 511, 127),
    'M': (0x0100, 0, 1023, 255),
    'S': (0x0000, 0, 999, -1),
    'C16': (0x0A00, 2, 199, 0),
    'C32': (0x0C00, 4, 255, -1),
}
# Latched by the CPU regardless of parameters (FX3U documentation; not read here).
FIXED_LATCH = {'M': (1024, 7679), 'S': (1000, 4095), 'D': (512, 7999), 'R': (0, 32767)}
CHUNK = 254


def plan(params):
    """List read spans for the parameter latch ranges plus unsupported fixed ranges."""
    spans, unsupported = [], []
    for kind, rng in params['latch'].items():
        base, size, top, qualified = MAP[kind]
        start, end = rng['start'], min(rng['end'], top)
        first = 200 if kind == 'C32' else 0
        if size:
            address, length = base + size * (start - first), size * (end - start + 1)
        else:
            address, length = base + start // 8, end // 8 - start // 8 + 1
        spans.append({'kind': kind, 'start': start, 'end': end, 'address': address,
                      'bytes': length,
                      'map': 'qualified' if end <= qualified else 'unverified_map'})
    for kind, (start, end) in FIXED_LATCH.items():
        unsupported.append({'kind': kind, 'start': start, 'end': end, 'status': 'not_supported'})
    return spans, unsupported


def _decode(span, raw):
    kind, start, end = span['kind'], span['start'], span['end']
    size = MAP[kind][1]
    if size:
        values = [int.from_bytes(raw[i:i + size], 'little') for i in range(0, len(raw), size)]
        return {f'{kind[0]}{start + i}': v for i, v in enumerate(values)}
    offset = start - start % 8
    return {f'{kind}{n}': (raw[(n - offset) // 8] >> (n % 8)) & 1 for n in range(start, end + 1)}


def dump(session, header=None):
    """Read header (unless given) and every planned span; no write, no STOP/RUN."""
    with session.lock:
        header = session.read_header() if header is None else header
        params = decode_parameters(header)
        spans, unsupported = plan(params)
        values, raw = {}, {}
        for span in spans:
            data = b''
            while len(data) < span['bytes']:
                count = min(CHUNK, span['bytes'] - len(data))
                data += session.read(span['address'] + len(data), count)
            raw[span['kind']] = data
            values.update(_decode(span, data))
        return {'parameters': params, 'spans': spans, 'not_supported': unsupported,
                'values': values, 'run': session.running(), 'scope': 'read-only'}, raw, header


def compare(before, after):
    """Return changed, missing and added keys between two retain-dump reports."""
    a, b = before['values'], after['values']
    changed = {k: {'before': a[k], 'after': b[k]} for k in a.keys() & b.keys() if a[k] != b[k]}
    return {'match': not changed and a.keys() == b.keys()
            and before['parameters']['latch'] == after['parameters']['latch'],
            'latch_ranges_equal': before['parameters']['latch'] == after['parameters']['latch'],
            'changed': dict(sorted(changed.items())),
            'only_before': sorted(a.keys() - b.keys()), 'only_after': sorted(b.keys() - a.keys())}


def load(path):
    return json.loads(open(path, encoding='utf-8').read())
