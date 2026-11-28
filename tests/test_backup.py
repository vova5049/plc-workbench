"""Read-only `backup` against a fake CPU; any write or mode command fails the test."""
import json
import struct
import sys

import pytest

from fx3u import cli, layout, retain
from fx3u.client import BASE, Session, frame

from test_params_retain import Memory, synthetic_header

PROGRAM = bytes.fromhex('0f00') + b'\xff' * 31998


def header_for(program, **kw):
    data = bytearray(synthetic_header(**kw))
    struct.pack_into('<H', data, 2, sum(v for (v,) in struct.iter_unpack('<H', program)) & 0xFFFF)
    return bytes(data)


class Cpu(Memory):
    """Memory fake with a program window, the M8018 clock bit and D8013-D8019."""
    def __init__(self, header, clock=True, fail=None):
        super().__init__(header)
        self.program, self.fail, self.header_reads = PROGRAM, fail, 0
        self.later_header = None
        if clock:
            self.extended[0][0x8C02] |= 0x04
        self.extended[0][0x801A:0x8028] = bytes.fromhex('36000100170017000B001A000100')

    def exchange(self, tx):
        if tx == frame('E0180005C'):
            self.header_reads += 1
            if self.header_reads > 1 and self.later_header:
                return frame(self.later_header.hex().upper())
        return super().exchange(tx)

    def image(self):
        return self.program

    def read_device_area(self, addr, count, area=0):
        if self.fail == 'retain' and area == 6:
            raise OSError('link lost')
        return super().read_device_area(addr, count, area)


@pytest.fixture
def qualified(monkeypatch):
    header = header_for(PROGRAM)
    monkeypatch.setattr(layout, 'OBSERVED_16K', layout.ProgramLayout(
        'fixture', BASE, 32000, layout.static_header_digest(header)))
    return header


def run(monkeypatch, tmp_path, cpu, out='b'):
    monkeypatch.setattr(Session, 'open', lambda *a: cpu)
    monkeypatch.setattr(sys, 'argv', ['fx3u', 'backup', '--port', 'M', '--wire-log',
                                      str(tmp_path / f'{out}.jsonl'), '--out-dir', str(tmp_path / out)])
    cli.main()


def test_backup_saves_every_part(monkeypatch, tmp_path, capsys, qualified):
    run(monkeypatch, tmp_path, Cpu(qualified))
    out = json.loads(capsys.readouterr().out)
    assert out['ok'] and out['errors'] == {} and out['header_unchanged']
    assert out['program']['region'] == 'full' and out['program']['checksum_valid']
    d = tmp_path / 'b'
    assert (d / 'program.bin').read_bytes() == PROGRAM and (d / 'program.il').exists()
    assert (d / 'header.bin').read_bytes() == qualified
    assert json.loads((d / 'clock.json').read_text())['datetime'] == '2026-11-23T23:01:54'
    assert 'D8004' in json.loads((d / 'diagnostics.json').read_text())['special_registers_unsigned']
    report, raw = retain.load_dir(d / 'retain')             # usable by retain-restore
    assert report['values']['D210'] == 0xBEEF and out['retain_values'] == len(report['values'])
    saved = json.loads((d / 'backup.json').read_text())
    assert set(saved['files']) >= {'program.bin', 'params.json', 'retain/retain.json'}


def test_failed_part_is_recorded_and_others_kept(monkeypatch, tmp_path, capsys, qualified):
    with pytest.raises(SystemExit) as exit_:
        run(monkeypatch, tmp_path, Cpu(qualified, clock=False, fail='retain'))
    assert exit_.value.code == 2
    out = json.loads(capsys.readouterr().out)
    assert set(out['errors']) == {'clock', 'retain'} and not out['ok']
    d = tmp_path / 'b'
    assert (d / 'program.bin').exists() and (d / 'backup.json').exists()
    assert not (d / 'retain').exists() and not (d / 'clock.json').exists()


def test_header_change_during_backup_is_not_ok(monkeypatch, tmp_path, capsys, qualified):
    cpu = Cpu(qualified)
    cpu.later_header = qualified[:2] + b'\0\0' + qualified[4:]
    with pytest.raises(SystemExit):
        run(monkeypatch, tmp_path, cpu)
    out = json.loads(capsys.readouterr().out)
    assert out['errors'] == {} and not out['header_unchanged'] and not out['ok']
    assert (tmp_path / 'b' / 'header-after.bin').read_bytes() == cpu.later_header


def test_unqualified_header_uses_default_region(monkeypatch, tmp_path, capsys):
    run(monkeypatch, tmp_path, Cpu(header_for(PROGRAM, title=b'OTHER')))
    out = json.loads(capsys.readouterr().out)
    assert out['ok'] and out['program']['region'] == 'default'
    assert 'full_region_refused' in out['program']


def test_existing_out_dir_refused_before_port(monkeypatch, tmp_path):
    (tmp_path / 'b').mkdir()
    with pytest.raises(SystemExit) as exit_:
        run(monkeypatch, tmp_path, None)
    assert exit_.value.code == 2
    assert not (tmp_path / 'b.jsonl').exists()     # the wire log is opened before the port


def test_report_written_when_interrupted(tmp_path, qualified):
    from fx3u.backup import backup

    class Stop(Cpu):
        def diagnostics(self):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        backup(Stop(qualified), tmp_path / 'b')
    saved = json.loads((tmp_path / 'b' / 'backup.json').read_text())
    assert 'aborted' in saved['errors'] and not saved['ok']
    assert (tmp_path / 'b' / 'program.bin').exists()


def test_error_registers_described():
    from fx3u.client import describe_errors
    registers = {f'D{n}': 0 for n in range(8060, 8070)}
    assert describe_errors(registers) == {}
    registers.update(D8060=1020, D8064=6403, D8067=6706, D8068=123)
    out = describe_errors(registers)
    assert out['D8060']['device'] == 'X20'
    assert out['D8064']['group'] == 'parameter' and out['D8067']['group'] == 'operation'
    assert out['D8068'] == {'value': 123, 'meaning': 'Step number of the latched operation error'}
    assert set(out) == {'D8060', 'D8064', 'D8067', 'D8068'}


def test_invalid_checksum_keeps_image_and_fails(tmp_path, qualified):
    from fx3u.backup import backup
    cpu = Cpu(qualified)
    cpu.program = PROGRAM[:-2] + bytes(2)
    report = backup(cpu, tmp_path / 'backup')
    assert not report['program']['checksum_valid'] and not report['ok']
    assert (tmp_path / 'backup/program.bin').read_bytes() == cpu.program
