"""Read-only backup and comparison of retentive (latched) device values.

Ranges come from the decoded parameter header. Addresses use the legacy
programming-port device map. Qualified bounds are listed in MAP; any span
beyond them (for example D400..D511) is reported as ``unverified_map``.
"""
import json

from .params import decode_parameters

# kind: base address, bytes per element (0 = bit), highest mapped number,
# qualified upper bound (inclusive) or -1. Bounds come from the 2026-11-23 bench
# comparison with live GX Works2 monitor values and one S write test
# (docs/evidence.md#address_map_20261123). Each span is one contiguous read,
# so values at known positions confirm base and stride for the whole span.
MAP = {
    'D': (0x1000, 2, 511, 399),
    'M': (0x0100, 0, 1023, 1023),
    'S': (0x0000, 0, 999, 999),
    'C16': (0x0A00, 2, 199, 199),
    'C32': (0x0C00, 4, 255, 255),
}
# Latched by the CPU regardless of parameters (FX3U documentation). Read through the
# extended device area (E00): D0.. at 0x4000 + 2n (qualified on the bench CPU against
# GX values, including D514/D516); M0.. bit-packed from 0x0000 (M0-M1023 equal the
# legacy map byte for byte; M1024+ not yet confirmed by a non-zero value).
# name: device letter, E00 base, bytes per element (0 = bit), start, end, qualification
FIXED_E00 = {'D_fixed': ('D', 0x4000, 2, 512, 7999, 'qualified'),
             'M_fixed': ('M', 0x0000, 0, 1024, 7679, 'unverified_map')}
FIXED_UNSUPPORTED = {'S': (1000, 4095), 'R': (0, 32767)}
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
        spans.append({'kind': kind, 'device': kind[0], 'size': size, 'area': 'legacy',
                      'start': start, 'end': end, 'address': address, 'bytes': length,
                      'map': 'qualified' if end <= qualified else 'unverified_map'})
    for kind, (device, base, size, start, end, status) in FIXED_E00.items():
        if size:
            address, length = base + size * start, size * (end - start + 1)
        else:
            address, length = base + start // 8, end // 8 - start // 8 + 1
        spans.append({'kind': kind, 'device': device, 'size': size, 'area': 'e00',
                      'start': start, 'end': end, 'address': address, 'bytes': length,
                      'map': status})
    for kind, (start, end) in FIXED_UNSUPPORTED.items():
        unsupported.append({'kind': kind, 'start': start, 'end': end, 'status': 'not_supported'})
    return spans, unsupported


def _decode(span, raw):
    device, size, start, end = span['device'], span['size'], span['start'], span['end']
    if size:
        values = [int.from_bytes(raw[i:i + size], 'little') for i in range(0, len(raw), size)]
        return {f'{device}{start + i}': v for i, v in enumerate(values)}
    offset = start - start % 8
    return {f'{device}{n}': (raw[(n - offset) // 8] >> (n % 8)) & 1 for n in range(start, end + 1)}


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
                read = session.read_device_area if span['area'] == 'e00' else session.read
                data += read(span['address'] + len(data), count)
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
