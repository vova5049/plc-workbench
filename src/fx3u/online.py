"""Online program change: same-size patches of the program region written in RUN.

Model: GX Works2 FX communication unit, export ProgramRandomRunWriteFX (static reading,
ECUNIT_PLC_FX.dll, 2026-11-23). GX sends 1..32 patches of at most 5 words; for each patch
it reads the current words, refuses when they differ from the expected old words, writes
the new words and reads them back. There is no STOP and no length change.

This module adds one rule of its own. Patches that lie after the END of the running
program are not executed, so they are written first. At most one patch may touch the
executed program, so the switch to the new program is a single write frame. A plan with
more than one such patch is refused unless the caller allows a non-atomic change
(GX itself writes them one by one).
"""
import json

from .client import digest  # noqa: F401  (re-exported for callers)
from .experimental_codec import assemble, disassemble

UNIT, MAX_PATCHES = 10, 32


class OnlineChangeRefused(ValueError):
    pass


def end_offset(image):
    """Byte offset of the END instruction (the executed program is image[:end + 2])."""
    try:
        instructions = disassemble(image)
        _, mapping = assemble(instructions, limit=len(image))
    except ValueError as exc:
        raise OnlineChangeRefused(f'Image does not decode: {exc}') from exc
    ends = [row['step'] for row in mapping if row['instruction'] == 'END']
    if not ends:
        raise OnlineChangeRefused('No END instruction')
    return 2 * ends[0]


def plan(current, candidate, *, allow_non_atomic=False):
    if len(candidate) < len(current):
        candidate = candidate + b'\xff' * (len(current) - len(candidate))
    if len(candidate) != len(current):
        raise OnlineChangeRefused('Candidate is longer than the program region')
    old_end, new_end = end_offset(current), end_offset(candidate)
    patches, i = [], 0
    while i < len(current):
        if current[i:i + 2] == candidate[i:i + 2]:
            i += 2
            continue
        j = i
        while j < len(current) and j - i < UNIT and current[j:j + 2] != candidate[j:j + 2]:
            j += 2
        patches.append({'offset': i, 'old': current[i:j].hex(), 'new': candidate[i:j].hex(),
                        'executed': i <= old_end})
        i = j
    if not patches:
        raise OnlineChangeRefused('Candidate equals the current program')
    if len(patches) > MAX_PATCHES:
        raise OnlineChangeRefused(f'{len(patches)} patches; GX limit is {MAX_PATCHES} - use deploy')
    executed = [p for p in patches if p['executed']]
    if len(executed) > 1 and not allow_non_atomic:
        raise OnlineChangeRefused(f'{len(executed)} patches touch the executed program; '
                                  'the change would not be a single write (use deploy)')
    ordered = [p for p in patches if not p['executed']] + executed
    return {'current_sha256': digest(current), 'candidate_sha256': digest(candidate),
            'old_end_offset': old_end, 'new_end_offset': new_end,
            'patches': ordered, 'atomic': len(executed) <= 1, 'temporary_stop': False}, candidate


def execute(session, expected_sha256, candidate, out_dir, *, allow_non_atomic=False):
    out_dir.mkdir(parents=True, exist_ok=False)
    with session.lock:
        current = session.image()
        (out_dir / 'before.bin').write_bytes(current)
        if digest(current) != expected_sha256:
            raise OnlineChangeRefused('Live program differs from --expected-sha256')
        change, candidate = plan(current, candidate, allow_non_atomic=allow_non_atomic)
        (out_dir / 'plan.json').write_text(json.dumps(change, indent=2) + '\n', encoding='utf-8')
        header_before, was_running = session.read_header(), session.running()
        written, error = [], None
        try:
            for patch in change['patches']:
                old, new = bytes.fromhex(patch['old']), bytes.fromhex(patch['new'])
                if session.read_program(patch['offset'], len(old)) != old:
                    raise OnlineChangeRefused(f"Words at {patch['offset']} changed since planning")
                session.write_program(patch['offset'], new)
                written.append(patch)
                if session.read_program(patch['offset'], len(new)) != new:
                    raise OnlineChangeRefused(f"Read-back mismatch at {patch['offset']}")
        except Exception as exc:  # roll back what was written, last patch first
            error = str(exc)
            for patch in reversed(written):
                session.write_program(patch['offset'], bytes.fromhex(patch['old']))
        after = session.image()
        (out_dir / 'after.bin').write_bytes(after)
        target = current if error else candidate
        report = {'ok': error is None and after == candidate, 'error': error,
                  'rolled_back': bool(error), 'patches_written': len(written),
                  'after_sha256': digest(after), 'after_matches_target': after == target,
                  'run_before': was_running, 'run_after': session.running(),
                  'header_checksum_before': header_before[2:4].hex(),
                  'header_checksum_after': session.read_header()[2:4].hex(),
                  'lowest_error_relay': session.diagnostics()['lowest_error_relay'],
                  'plan': change}
        (out_dir / 'report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        return report
