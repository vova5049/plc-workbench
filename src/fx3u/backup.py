"""Read-only full backup in one pass: program, parameter header, latched values, clock.

Nothing is written to the CPU and the RUN/STOP state is not changed. Each part is saved
as soon as it is read; a failed part is recorded in ``backup.json`` and the other parts
are still read. The ``retain`` sub-directory has the ``retain-dump`` layout, so
``retain-restore`` and ``retain-compare`` accept it.
"""
import json
from datetime import datetime, timezone

from .client import digest

SCOPE = ('Read-only: program window, 92-byte parameter header, latched device values, '
         'clock and diagnostics. Not included: parameter blocks after the header, '
         'comment blocks, non-latched device values, memory cassette.')


def _bytes(data):
    if isinstance(data, (dict, list)):
        return (json.dumps(data, indent=2) + '\n').encode('utf-8')
    return data


def _write(out_dir, name, data):
    path = out_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_bytes(data))


def _program(session, header):
    """Full 32,000-byte window when the header is the qualified layout, else the default."""
    from .layout import qualify_program_header, validate_program_checksum
    info = {}
    try:
        qualify_program_header(header)
    except ValueError as exc:
        info['region'] = 'default'
        info['full_region_refused'] = str(exc)
        return session.image(), info
    session.qualify_full_region()
    data = session.image()
    info['region'] = 'full'
    try:
        validate_program_checksum(header, data)
        info['checksum_valid'] = True
    except ValueError as exc:
        info['checksum_valid'] = False
        info['checksum_error'] = str(exc)
    return data, info


def _il(data, region):
    if region == 'full':
        from .experimental_codec import disassemble
    else:
        from .bytecode import disassemble
    return '\n'.join(map(str, disassemble(data))) + '\n'


def backup(session, out_dir):
    """Read every part into the new directory ``out_dir``; return the report.

    ``report['ok']`` is True only when every part was read and the header read at the
    end equals the header read at the start (the header holds the program checksum,
    so a program change during the backup is detected)."""
    from . import retain, rtc
    from .params import decode_parameters
    out_dir.mkdir(parents=True, exist_ok=False)
    report = {'scope': SCOPE, 'started': datetime.now(timezone.utc).isoformat(),
              'files': {}, 'errors': {}}
    files, errors = report['files'], report['errors']

    def save(name, data):
        _write(out_dir, name, data)
        files[name] = digest(_bytes(data))

    def part(name, fn):
        try:
            return fn()
        except (OSError, ValueError) as exc:     # ClockError is a ValueError
            errors[name] = str(exc)
            return None

    header = header_after = None
    try:
        with session.lock:
            report['run_before'] = part('run_before', session.running)
            header = part('header', session.read_header)
            if header is not None:
                save('header.bin', header)
                info = part('parameters', lambda: decode_parameters(header))
                if info is not None:
                    save('params.json', info)
                    report['parameter_warnings'] = info['warnings']
                program = part('program', lambda: _program(session, header))
                if program is not None:
                    data, report['program'] = program
                    report['program'].update({'bytes': len(data), 'sha256': digest(data)})
                    save('program.bin', data)
                    try:            # IL is a convenience; program.bin is the backup
                        save('program.il', _il(data, report['program']['region']).encode('utf-8'))
                    except ValueError as exc:
                        report['program']['il_error'] = str(exc)
                dumped = part('retain', lambda: retain.dump(session, header))
                if dumped is not None:
                    values, raw, _ = dumped
                    save('retain/header.bin', header)
                    for kind, chunk in raw.items():
                        save(f'retain/{kind}.bin', chunk)
                    save('retain/retain.json', values)
                    report['retain_values'] = len(values['values'])
            clock = part('clock', lambda: rtc.read_clock(session))
            if clock is not None:
                save('clock.json', clock)
            diagnostics = part('diagnostics', session.diagnostics)
            if diagnostics is not None:
                save('diagnostics.json', diagnostics)
            header_after = part('header_after', session.read_header)
            report['run_after'] = part('run_after', session.running)
    except BaseException as exc:                 # e.g. Ctrl+C: keep the report, then stop
        errors['aborted'] = repr(exc)
        raise
    finally:
        _finish(out_dir, report, header, header_after, save)
    return report


def _finish(out_dir, report, header, header_after, save):
    report['header_unchanged'] = (header is not None and header_after is not None
                                  and header == header_after)
    if header_after is not None and header is not None and not report['header_unchanged']:
        save('header-after.bin', header_after)
    report['finished'] = datetime.now(timezone.utc).isoformat()
    report['ok'] = (not report['errors'] and report['header_unchanged']
                    and report.get('program', {}).get('checksum_valid') is not False)
    _write(out_dir, 'backup.json', report)
