"""Online program change in RUN, the way GX Works2 does it.

Passive trace of a GX Works2 ladder *online program change* on the bench CPU 3.11
(2026-11-23) showed:

1. ``F8`` returns the address of END in the running program;
2. GX reads the words around the change;
3. ``FC`` + address (5 hex) + old length (4 hex) + new length (4 hex) + new bytes replaces
   one block; the length may change and the CPU moves the rest of the program;
4. M8105 (write during RUN) is ON until the CPU has applied it;
5. ``F8`` again returns the new END address; GX reads the block back.

There is no STOP. The tool replaces exactly one block, from the first instruction that
differs to the last one, so the switch is one frame. Before the frame it checks the live
program against --expected-sha256 and the END address; after it, it reads the whole
program back. If the result differs, it sends the reverse FC frame.
"""
from contextlib import contextmanager
import json
import time

from .client import BASE, NakError, digest
from .experimental_codec import assemble, disassemble

UNIT = 64


class OnlineChangeRefused(ValueError):
    pass


def _layout(image):
    """(END offset, instruction start offsets up to and including END)."""
    try:
        _, mapping = assemble(disassemble(image), limit=len(image))
    except ValueError as exc:
        raise OnlineChangeRefused(f'Image does not decode: {exc}') from exc
    starts = [2 * row['step'] for row in mapping]
    return starts[-1], starts


def end_offset(image):
    return _layout(image)[0]


def plan(current, candidate):
    if len(candidate) < len(current):
        candidate = candidate + b'\xff' * (len(current) - len(candidate))
    if len(candidate) != len(current):
        raise OnlineChangeRefused('Candidate is longer than the program region')
    old_end, old_starts = _layout(current)
    new_end, new_starts = _layout(candidate)
    if candidate[new_end + 2:].strip(b'\xff'):
        raise OnlineChangeRefused('Candidate has data after END')
    old, new = current[:old_end + 2], candidate[:new_end + 2]
    if old == new:
        raise OnlineChangeRefused('Candidate equals the current program')
    prefix = 0
    while prefix < min(len(old), len(new)) and old[prefix] == new[prefix]:
        prefix += 1
    common = sorted(set(old_starts) & set(new_starts))
    start = max(b for b in common if b <= prefix)
    suffix = 0
    while suffix < min(len(old), len(new)) - start and old[-1 - suffix] == new[-1 - suffix]:
        suffix += 1
    tails = ({len(old) - b for b in old_starts} & {len(new) - b for b in new_starts}) | {0}
    tail = max(t for t in tails if t <= suffix and len(old) - t > start and len(new) - t > start)
    if len(old) - tail == old_end:
        tail = 0                                  # GX keeps END inside the block
    if tail == 0 and start > 0:                   # and starts one instruction earlier
        start = common[common.index(start) - 1]
    old_block, new_block = old[start:len(old) - tail], new[start:len(new) - tail]
    if len(old_block) > UNIT or len(new_block) > UNIT:
        raise OnlineChangeRefused(f'Change of {len(old_block)} -> {len(new_block)} bytes; '
                                  f'online limit here is {UNIT} bytes (use deploy)')
    return {'current_sha256': digest(current), 'candidate_sha256': digest(candidate),
            'old_end_offset': old_end, 'new_end_offset': new_end,
            'offset': start, 'old': old_block.hex(), 'new': new_block.hex(),
            'frame': f"FC{BASE + start:05X}{len(old_block):04X}{len(new_block):04X}{new_block.hex().upper()}",
            'temporary_stop': False}, candidate


def _wait_applied(session, timeout=5.0):
    deadline = time.monotonic() + timeout
    while session.status_bit(8105):
        if time.monotonic() >= deadline:
            raise OnlineChangeRefused('M8105 stayed ON')
        time.sleep(.1)


def _active_errors(diagnostics):
    active = dict(diagnostics.get('errors', {}))
    if diagnostics['lowest_error_relay']:
        active['lowest_error_relay'] = diagnostics['lowest_error_relay']
    return active


def _recover(session, report, current, change, old, new):
    errors = report['read_errors']
    try:
        if getattr(session, 'sync_uncertain', False):
            session.resynchronize()
        if (session.running() and session.read_program(change['offset'], len(new)) == new
                and session.program_end() == change['new_end_offset']):
            report['rollback_attempted'] = True
            session.replace_program(change['offset'], len(new), old)
            report['rollback_acknowledged'] = True
            _wait_applied(session)
    except Exception as exc:
        errors['rollback'] = repr(exc)
    if getattr(session, 'sync_uncertain', False):
        _read(errors, 'resynchronize', session.resynchronize)
    after = _read(errors, 'after', session.image)
    end = _read(errors, 'end_after', session.program_end)
    report['original_verified'] = after == current and end == change['old_end_offset']
    report['rollback_verified'] = report['rollback_attempted'] and report['original_verified']
    report['rolled_back'] = report['rollback_verified']
    return after


@contextmanager
def change_report(out_dir):
    out_dir.mkdir(parents=True, exist_ok=False)
    report = {'ok': False, 'error': None, 'read_errors': {}, 'rollback_attempted': False,
              'rollback_acknowledged': False, 'rollback_verified': False, 'rolled_back': False,
              'program_verified': False, 'write_acknowledged': False, 'status': 'refused'}
    try:
        yield report
    except BaseException as exc:
        report['ok'] = False
        if report['status'] == 'ok':
            report['status'] = 'uncertain'
        report['error'] = repr(exc)
        raise
    finally:
        (out_dir / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')


def execute(session, expected_sha256, candidate, out_dir):
    with change_report(out_dir) as report:
        return execute_with_report(session, expected_sha256, candidate, out_dir, report)


def execute_with_report(session, expected_sha256, candidate, out_dir, report):
    with session.lock:
        current = session.image()
        (out_dir / 'before.bin').write_bytes(current)
        if digest(current) != expected_sha256:
            raise OnlineChangeRefused('Live program differs from --expected-sha256')
        change, candidate = plan(current, candidate)
        report['plan'] = change
        (out_dir / 'plan.json').write_text(json.dumps(change, indent=2) + '\n', encoding='utf-8')
        if session.program_end() != change['old_end_offset']:
            raise OnlineChangeRefused('END address of the running program differs from the image')
        old, new = bytes.fromhex(change['old']), bytes.fromhex(change['new'])
        if session.read_program(change['offset'], len(old)) != old:
            raise OnlineChangeRefused('Program changed since planning')
        report['diagnostics_before'] = session.diagnostics()
        report['run_before'] = session.running()
        if not report['run_before']:
            raise OnlineChangeRefused('Online change requires RUN')
        report['status'] = 'uncertain'
        try:
            session.replace_program(change['offset'], len(old), new)
            report['write_acknowledged'] = True
            _wait_applied(session)
            if session.program_end() != change['new_end_offset']:
                raise OnlineChangeRefused('END address after the change differs')
            after = session.image()
            if after != candidate:
                raise OnlineChangeRefused('Program read-back differs from the candidate')
            report['program_verified'] = True
            _record_image(out_dir, report, after, candidate)
            _record_cpu(session, report)
            report['ok'] = report['run_after'] is True and report['new_errors'] == {}
            if report['ok']:
                report['status'] = 'ok'
            elif report['run_after'] is not None and report['new_errors'] is not None:
                report['status'] = 'cpu check failed'   # program written and verified
        except BaseException as exc:
            report['error'] = repr(exc)
            if isinstance(exc, NakError) and not report['write_acknowledged']:
                after = _read(report['read_errors'], 'after', session.image)
                report['status'] = 'write failed'
            else:
                after = _recover(session, report, current, change, old, new)
                if report['original_verified']:
                    report['status'] = 'write failed'
            _record_image(out_dir, report, after, current)
            _record_cpu(session, report)
            if not isinstance(exc, Exception):
                raise
        return report


def _record_image(out_dir, report, after, target):
    if after is not None:
        (out_dir / 'after.bin').write_bytes(after)
    report['after_sha256'] = digest(after) if after is not None else None
    report['after_matches_target'] = after == target if after is not None else None


def _record_cpu(session, report):
    errors = report['read_errors']
    diagnostics = report['diagnostics_after'] = _read(errors, 'diagnostics', session.diagnostics)
    report['run_after'] = _read(errors, 'run_after', session.running)
    report['lowest_error_relay'] = diagnostics['lowest_error_relay'] if diagnostics else None
    report['new_errors'] = None
    if diagnostics:
        previous = _active_errors(report['diagnostics_before'])
        report['new_errors'] = {k: v for k, v in _active_errors(diagnostics).items()
                                if previous.get(k) != v}


def _read(errors, name, read):
    """Read for the report; a failure is recorded, so report.json is always written."""
    try:
        return read()
    except Exception as exc:
        errors[name] = str(exc)
        return None
