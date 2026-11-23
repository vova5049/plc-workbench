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
import json
import time

from .client import BASE, digest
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


def _apply(session, offset, old_block, new_block, timeout=5.0):
    session.replace_program(offset, len(old_block), new_block)
    deadline = time.monotonic() + timeout
    while session.status_bit(8105):
        if time.monotonic() >= deadline:
            raise OnlineChangeRefused('M8105 stayed ON')
        time.sleep(.1)


def execute(session, expected_sha256, candidate, out_dir):
    out_dir.mkdir(parents=True, exist_ok=False)
    with session.lock:
        current = session.image()
        (out_dir / 'before.bin').write_bytes(current)
        if digest(current) != expected_sha256:
            raise OnlineChangeRefused('Live program differs from --expected-sha256')
        change, candidate = plan(current, candidate)
        (out_dir / 'plan.json').write_text(json.dumps(change, indent=2) + '\n', encoding='utf-8')
        if session.program_end() != change['old_end_offset']:
            raise OnlineChangeRefused('END address of the running program differs from the image')
        old, new = bytes.fromhex(change['old']), bytes.fromhex(change['new'])
        if session.read_program(change['offset'], len(old)) != old:
            raise OnlineChangeRefused('Program changed since planning')
        was_running, error = session.running(), None
        try:
            _apply(session, change['offset'], old, new)
            if session.program_end() != change['new_end_offset']:
                raise OnlineChangeRefused('END address after the change is not the planned one')
            after = session.image()
            if after != candidate:
                raise OnlineChangeRefused('Program read-back differs from the candidate')
        except Exception as exc:
            error, after = str(exc), None
        rolled_back, read_errors = False, {}
        if error is not None:
            try:
                if session.read_program(change['offset'], len(new)) == new:
                    _apply(session, change['offset'], new, old)
                    rolled_back = True          # only when the reverse frame was applied
            except Exception as exc:
                read_errors['rollback'] = str(exc)
            after = _read(read_errors, 'after', session.image)
        if after is not None:
            (out_dir / 'after.bin').write_bytes(after)
        relay = _read(read_errors, 'diagnostics', session.diagnostics)
        report = {'ok': error is None, 'error': error, 'rolled_back': rolled_back,
                  'after_sha256': digest(after) if after is not None else None,
                  'after_matches_target': (after == (current if error else candidate)
                                           if after is not None else None),
                  'run_before': was_running,
                  'run_after': _read(read_errors, 'run_after', session.running),
                  'lowest_error_relay': relay['lowest_error_relay'] if relay else None,
                  'read_errors': read_errors, 'plan': change}
        (out_dir / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        return report


def _read(errors, name, read):
    """Read for the report; a failure is recorded, so report.json is always written."""
    try:
        return read()
    except Exception as exc:
        errors[name] = str(exc)
        return None
