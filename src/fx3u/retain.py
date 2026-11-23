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
# Latched by the CPU regardless of parameters (FX3U documentation). Read through
# extended device reads E0<area>, qualified on the bench CPU 2026-11-23 by GX values
# (D) and GX write/reset tests (M1024, M7679, S1000, S4095, R0, R32767):
# D at area 0, 0x4000 + 2n; M bit-packed from area 0, 0x8800; S from area 0, 0x8CE0;
# R at area 6, 2n. name: device, area, base, bytes per element (0 = bit), start, end
FIXED = {'D_fixed': ('D', 0, 0x4000, 2, 512, 7999),
         'M_fixed': ('M', 0, 0x8800, 0, 1024, 7679),
         'S_fixed': ('S', 0, 0x8CE0, 0, 1000, 4095),
         'R': ('R', 6, 0x0000, 2, 0, 32767)}
# Retentive timers (FX3U documentation: T246-T249 1 ms, T250-T255 100 ms) read through
# the legacy map T<n> = 0x0800 + 2n. The map is qualified for T0-T48 in this project;
# T246-T255 held no non-zero value on the bench, so it stays unverified.
FIXED_LEGACY = {'T_retentive': ('T', 0x0800, 2, 246, 255, 'unverified_map')}
CHUNK = 254


def plan(params):
    """List read spans for the parameter latch ranges and the fixed latch ranges.
    ``unsupported`` stays in the report format and is empty while every range is mapped."""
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
    for kind, (device, area, base, size, start, end) in FIXED.items():
        if size:
            address, length = base + size * start, size * (end - start + 1)
        else:
            address, length = base + start // 8, end // 8 - start // 8 + 1
        spans.append({'kind': kind, 'device': device, 'size': size, 'area': area,
                      'start': start, 'end': end, 'address': address, 'bytes': length,
                      'map': 'qualified'})
    for kind, (device, base, size, start, end, status) in FIXED_LEGACY.items():
        spans.append({'kind': kind, 'device': device, 'size': size, 'area': 'legacy',
                      'start': start, 'end': end, 'address': base + size * start,
                      'bytes': size * (end - start + 1), 'map': status})
    return spans, unsupported


PARAM_NAMES = {'M': 'M', 'S': 'S', 'C16': 'C', 'C32': 'C', 'D': 'D'}


def ranges(params):
    """Which devices are retentive now: parameter latch ranges plus fixed CPU ranges.

    Each entry gives its source, whether retain-dump reads it, and the map status. A
    battery-less candidate flag in PLC System(1) is reported because it can make the
    CPU drop latched values at power loss."""
    spans = {s['kind']: s for s in plan(params)[0]}
    out = []
    for kind, rng in params['latch'].items():
        span = spans[kind]
        entry = {'device': PARAM_NAMES[kind], 'start': rng['start'], 'end': rng['end'],
                 'source': 'parameters', 'retain_dump': 'yes', 'map': span['map']}
        if kind in ('C16', 'C32'):
            entry['width'] = 16 if kind == 'C16' else 32
        if span['end'] < rng['end']:
            entry['retain_dump'] = f"to {span['device']}{span['end']}"
        out.append(entry)
    for kind in list(FIXED) + list(FIXED_LEGACY):
        span = spans[kind]
        out.append({'device': span['device'], 'start': span['start'], 'end': span['end'],
                    'source': 'fixed', 'retain_dump': 'yes', 'map': span['map']})
    system = params['plc_system_1']
    return {'ranges': out,
            'battery_less_candidate': bool(system['flag_bit12'] or system['flag_bit14']),
            'warnings': params['warnings']}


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
                address = span['address'] + len(data)
                data += (session.read(address, count) if span['area'] == 'legacy'
                         else session.read_device_area(address, count, span['area']))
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
