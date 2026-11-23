"""Read-only backup and comparison of retentive (latched) device values.

Ranges come from the decoded parameter header (MAP) plus the fixed CPU latch
ranges (FIXED). Every span is read with addresses qualified on the bench CPU.
"""
import json
import time

from .params import decode_parameters

# Parameter latch ranges. kind: read area ('legacy' map or extended area 0), base
# address, bytes per element (0 = bit), highest number GX allows in parameters.
# Area-0 addresses are the ones GX Works2 reads in Read from PLC -> Device Memory
# (docs/evidence.md#gx_read_trace_20261123); GX does not read C200-C255 there, so
# 32-bit counters use the legacy map, qualified by GX monitor values (C235/C236).
MAP = {
    'D': (0, 0x4000, 2, 511),
    'M': (0, 0x8800, 0, 1023),
    'S': (0, 0x8CE0, 0, 999),
    'C16': (0, 0x0A00, 2, 199),
    'C32': ('legacy', 0x0C00, 4, 255),
}
# Latched by the CPU regardless of parameters (FX3U documentation). Read through
# extended device reads E0<area>, qualified on the bench CPU 2026-11-23 by GX values
# (D) and GX write/reset tests (M1024, M7679, S1000, S4095, R0, R32767):
# D at area 0, 0x4000 + 2n; M bit-packed from area 0, 0x8800; S from area 0, 0x8CE0;
# R at area 6, 2n. name: device, area, base, bytes per element (0 = bit), start, end
FIXED = {'D_fixed': ('D', 0, 0x4000, 2, 512, 7999),
         'M_fixed': ('M', 0, 0x8800, 0, 1024, 7679),
         'S_fixed': ('S', 0, 0x8CE0, 0, 1000, 4095),
         'R': ('R', 6, 0x0000, 2, 0, 32767),
         'T_retentive': ('T', 0, 0x1000, 2, 246, 255)}
# T_retentive: retentive timers (FX3U documentation: T246-T249 1 ms, T250-T255 100 ms).
# Current values at area 0, 0x1000 + 2n: GX Works2 "Read from PLC -> Device Memory"
# reads T0-T511 there (passive trace 2026-11-23). GX read and retain-dump agreed on all
# 18664 compared D/M/S/C/T values; all T values were 0 on the bench.
CHUNK = 254


def plan(params):
    """List read spans for the parameter latch ranges and the fixed latch ranges.
    ``unsupported`` stays in the report format and is empty while every range is mapped."""
    spans, unsupported = [], []
    for kind, rng in params['latch'].items():
        area, base, size, top = MAP[kind]
        start, end = rng['start'], min(rng['end'], top)
        first = 200 if kind == 'C32' else 0
        if size:
            address, length = base + size * (start - first), size * (end - start + 1)
        else:
            address, length = base + start // 8, end // 8 - start // 8 + 1
        spans.append({'kind': kind, 'device': kind[0], 'size': size, 'area': area,
                      'start': start, 'end': end, 'address': address, 'bytes': length,
                      'map': 'qualified'})
    for kind, (device, area, base, size, start, end) in FIXED.items():
        if size:
            address, length = base + size * start, size * (end - start + 1)
        else:
            address, length = base + start // 8, end // 8 - start // 8 + 1
        spans.append({'kind': kind, 'device': device, 'size': size, 'area': area,
                      'start': start, 'end': end, 'address': address, 'bytes': length,
                      'map': 'qualified'})
    return spans, unsupported


PARAM_NAMES = {'M': 'M', 'S': 'S', 'C16': 'C', 'C32': 'C', 'D': 'D'}


def ranges(params):
    """Which devices are retentive now: parameter latch ranges plus fixed CPU ranges.

    Each entry gives its source, whether retain-dump reads it, and the map status. A
    Battery Less Drive in PLC System(1) is reported because it can make the CPU
    drop latched values at power loss."""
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
    for kind in FIXED:
        span = spans[kind]
        out.append({'device': span['device'], 'start': span['start'], 'end': span['end'],
                    'source': 'fixed', 'retain_dump': 'yes', 'map': span['map']})
    system = params['plc_system_1']
    return {'ranges': out,
            'battery_less_drive': system['battery_less_drive'],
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


WRITE_UNIT = 64  # bytes per planned write frame
# Write commands qualified on the bench CPU 2026-11-23 (docs/evidence.md#write_20261123):
# E10 (area 0: D7000 word, M7000-M7007 and S2000-S2007 bytes), E16 (R100) and the legacy
# '1' frame for 32-bit counters (C230), each with read-back, GX monitor check and reset.
QUALIFIED_WRITE_AREAS = {0, 6, 'legacy'}


def _encode(span, raw, values):
    """Span bytes with the device values from ``values`` applied over ``raw``.

    Bits outside the span that share a byte with it keep their ``raw`` (current) state."""
    data, device, size, start, end = bytearray(raw), span['device'], span['size'], span['start'], span['end']
    offset = start - start % 8
    for n in range(start, end + 1):
        value = values[f'{device}{n}']
        if size:
            data[(n - start) * size:(n - start + 1) * size] = value.to_bytes(size, 'little')
        else:
            mask = 1 << (n % 8)
            index = (n - offset) // 8
            data[index] = data[index] | mask if value else data[index] & ~mask
    return bytes(data)


def _frame_text(area, address, data):
    head = '1' if area == 'legacy' else f'E1{area}'
    return f'{head}{address:04X}{len(data):02X}{data.hex().upper()}'


def restore_plan(backup, current, current_raw):
    """Plan writes that would bring the current values back to ``backup``. Plans only.

    Refuses when the latch ranges differ or a backup value is missing. Every write
    covers changed bytes only, at most WRITE_UNIT bytes, in the span's own read area;
    the write command mirrors the read (E1<area> for E0<area>, 1 for legacy 0); each
    write says whether that command is hardware-qualified."""
    if backup['parameters']['latch'] != current['parameters']['latch']:
        raise ValueError('Latch ranges differ between backup and CPU; refusing to plan a restore')
    if backup['spans'] != current['spans']:
        raise ValueError('Read spans differ between backup and CPU; refusing to plan a restore')
    writes = []
    for span in current['spans']:
        raw = current_raw[span['kind']]
        names = [f"{span['device']}{n}" for n in range(span['start'], span['end'] + 1)]
        missing = [n for n in names if n not in backup['values']]
        if missing:
            raise ValueError(f'Backup has no value for {missing[0]}')
        target = _encode(span, raw, backup['values'])
        diff = [(_offset(span, n), n) for n in names if backup['values'][n] != current['values'][n]]
        size = span['size'] or 1
        differs = [target[k:k + size] != raw[k:k + size] for k in range(0, len(target), size)]
        k = 0
        while k < len(differs):
            if not differs[k]:
                k += 1
                continue
            first = k
            while k < len(differs) and differs[k] and (k - first + 1) * size <= WRITE_UNIT:
                k += 1
            i, j = first * size, k * size
            data = target[i:j]
            changed = [n for offset, n in diff if i <= offset < j]
            writes.append({'kind': span['kind'], 'area': span['area'],
                           'address': span['address'] + i, 'data_hex': data.hex(),
                           'devices': changed,
                           'command': _frame_text(span['area'], span['address'] + i, data),
                           'write_qualified': span['area'] in QUALIFIED_WRITE_AREAS})
    return {'writes': writes, 'changed_values': sum(len(w['devices']) for w in writes),
            'write_frames': len(writes),
            'unqualified_frames': sum(not w['write_qualified'] for w in writes),
            'scope': 'plan-only'}


def _offset(span, name):
    n = int(name[1:])
    if span['size']:
        return (n - span['start']) * span['size']
    return (n - (span['start'] - span['start'] % 8)) // 8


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


def load_dir(path):
    """Load a retain-dump output directory: (report, raw bytes per span kind)."""
    from pathlib import Path
    path = Path(path)
    report = load(path / 'retain.json')
    raw = {s['kind']: (path / f"{s['kind']}.bin").read_bytes() for s in report['spans']}
    for s in report['spans']:
        if len(raw[s['kind']]) != s['bytes']:
            raise ValueError(f"{s['kind']}.bin has {len(raw[s['kind']])} bytes, expected {s['bytes']}")
    return report, raw



def _save(directory, report, raw):
    directory.mkdir()
    (directory / 'retain.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    for kind, data in raw.items():
        (directory / f'{kind}.bin').write_bytes(data)


def _write_frames(session, writes, data_key, done=None):
    for w in writes:
        data = bytes.fromhex(w[data_key])
        if done is not None:
            done.append(w)
        if w['area'] == 'legacy':
            session.write_legacy_counter32(w['address'], data)
            back = session.read(w['address'], len(data))
        else:
            session.write_device_area(w['address'], data, w['area'])
            back = session.read_device_area(w['address'], len(data), w['area'])
        if back != data:
            raise ValueError(f"Read-back differs at area {w['area']} 0x{w['address']:04X}")


class _Unchanged(ValueError):
    """Values moved between planning and STOP; nothing was written."""


def restore(session, backup, out_dir, *, execute=False, leave_stopped=False):
    """Restore latched values from a retain-dump ``backup`` report.

    Reads every span in the current mode (saved to out_dir/before) and plans changed
    elements only; refuses any frame whose write command is not hardware-qualified.
    Without ``execute`` it stops there. With ``execute``: STOP (when RUN); re-read each
    planned frame and abort without writing if it no longer holds the planned
    before-bytes; write each frame and compare its read-back; RUN when the CPU was RUN
    (unless ``leave_stopped``). STOP therefore lasts only for the planned frames.
    Values outside the frames are not written: they equalled the backup at planning.
    On a failure after the first write and before the last one, the before-bytes of the
    written frames are written back with read-back, then RUN; a failure of the return to
    RUN alone does not undo verified writes. No write is retried. After a successful
    write a full read compares every value with the backup (values the program changed
    between planning and STOP show up as residual differences and make ok False).
    """
    from pathlib import Path
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=False)
    with session.lock:
        current, raw, _ = dump(session)
        _save(out_dir / 'before', current, raw)
        result = restore_plan(backup, current, raw)
        for w in result['writes']:
            span = next(s for s in current['spans'] if s['kind'] == w['kind'])
            offset = w['address'] - span['address']
            w['before_hex'] = raw[w['kind']][offset:offset + len(w['data_hex']) // 2].hex()
        (out_dir / 'plan.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
        report = {'ok': False, 'executed': False, 'write_frames': len(result['writes']),
                  'changed_values': result['changed_values'],
                  'initial_run': current['run'], 'leave_stopped': leave_stopped,
                  'verification': 'per-frame read-back in STOP'}
        if result['unqualified_frames']:
            raise ValueError(f"{result['unqualified_frames']} planned frame(s) use a write command "
                             'that is not hardware-qualified; nothing was written')
        if not execute or not result['writes']:
            report.update(ok=True, final_cpu_mode='RUN' if current['run'] else 'STOP')
            return report
        was_running = current['run']
        report['executed'] = True
        written, writes_done = [], False
        started = time.monotonic()
        try:
            if was_running:
                session.set_running(False)
            if session.running():
                raise _Unchanged('STOP verification failed before any write')
            for w in result['writes']:
                size = len(w['before_hex']) // 2
                now = (session.read(w['address'], size) if w['area'] == 'legacy'
                       else session.read_device_area(w['address'], size, w['area']))
                if now.hex() != w['before_hex']:
                    raise _Unchanged(f"Values at area {w['area']} 0x{w['address']:04X} changed "
                                     'after planning; nothing was written')
            _write_frames(session, result['writes'], 'data_hex', written)
            writes_done = True
            if was_running and not leave_stopped:
                session.set_running(True)
            report['stop_seconds'] = round(time.monotonic() - started, 3)
            report.update(ok=True, final_cpu_mode='RUN' if session.running() else 'STOP')
        except BaseException as exc:
            report['error'] = str(exc)
            report['written_frames'] = len(written)
            try:
                if writes_done:
                    report['recovery'] = 'not needed: all frames written and verified; mode change failed'
                elif written:
                    if session.running():
                        session.set_running(False)
                    _write_frames(session, written, 'before_hex')
                    report['recovery'] = 'before bytes of written frames restored'
                else:
                    report['recovery'] = 'not needed: nothing was written'
                if was_running and not leave_stopped and not session.running():
                    session.set_running(True)
            except BaseException as recovery_exc:
                report['recovery'] = f'failed: {recovery_exc}'
            try:
                report['final_cpu_mode'] = 'RUN' if session.running() else 'STOP'
            except BaseException:
                report['final_cpu_mode'] = 'unknown'
            report['stop_seconds'] = round(time.monotonic() - started, 3)
            if not writes_done:
                return report
        # Values outside the frames were equal at planning, but the program may have changed
        # them before STOP. A full read after the restore shows what still differs.
        try:
            after, after_raw, _ = dump(session)
            _save(out_dir / 'after', after, after_raw)
            residual = compare(backup, after)['changed']
            report['residual_differences'] = len(residual)
            if residual:
                report['ok'] = False
                report['residual_sample'] = dict(list(residual.items())[:20])
        except BaseException as exc:
            report['ok'] = False
            report['final_check_error'] = str(exc)
        return report
