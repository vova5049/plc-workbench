"""Real-time clock read and set, against a fake CPU that models the M8015 hold."""
import datetime as dt
import json
import sys
import threading

import pytest

from fx3u import cli, rtc
from fx3u.client import Session, frame

BENCH = bytes.fromhex('36000100170017000B001A000100')   # 2026-11-23 23:01:54 Monday (bench read)


class Clock(Session):
    """Answers the exact frames GX used; a clock write without the M8015 hold fails."""
    def __init__(self, registers=BENCH, present=True, error_after_write=False):
        self.lock = threading.RLock()
        self.registers, self.hold, self.sent = bytearray(registers), False, []
        self.m8000 = bytearray(64)
        self.m8000[2] = 0x04 if present else 0
        self.error_after_write = error_after_write

    def exchange(self, tx):
        self.sent.append(tx)
        body = tx[1:-3].decode()
        if body.startswith('E00801A0E'):
            return frame(self.registers.hex().upper())
        if body.startswith('E008C'):
            addr, count = int(body[3:7], 16), int(body[7:9], 16)
            return frame(self.m8000[addr - 0x8C00:addr - 0x8C00 + count].hex().upper())
        if body in ('E70F60', 'E80F60'):
            self.hold = body == 'E70F60'
            return b'\x06'
        if body.startswith('E10801A0E'):
            assert self.hold, 'clock written without M8015 hold'
            self.registers[:] = bytes.fromhex(body[9:])
            if self.error_after_write:
                self.m8000[2] |= 0x08
            return b'\x06'
        raise AssertionError(tx)

    def close(self):
        pass


def test_decode_bench_registers():
    info = rtc.decode(BENCH)
    assert info['datetime'] == '2026-11-23T23:01:54' and info['year_digits'] == 2 and info['weekday_ok']


def test_encode_two_and_four_digit_years_and_weekday():
    when = dt.datetime(2026, 11, 23, 23, 2, 57)
    assert rtc.encode(when, 2).hex() == '39000200170017000b001a000100'   # GX frame in the bench trace
    assert rtc.decode(rtc.encode(when, 4))['datetime'] == when.isoformat()
    assert rtc.encode(dt.datetime(2026, 11, 22), 2)[12] == 0                # Sunday = 0
    with pytest.raises(rtc.ClockError):
        rtc.encode(dt.datetime(2080, 1, 1), 2)


def test_read_clock_requires_m8018():
    assert rtc.read_clock(Clock())['clock_error'] is False
    with pytest.raises(rtc.ClockError):
        rtc.read_clock(Clock(present=False))


def test_set_clock_sends_gx_sequence_and_releases_hold():
    cpu = Clock()
    when = dt.datetime(2026, 11, 23, 23, 2, 57)
    result = rtc.set_clock(cpu, when)
    assert result['ok'] and result['drift_s'] == 0 and not cpu.hold
    bodies = [tx[1:-3].decode() for tx in cpu.sent]
    writes = [b for b in bodies if b[:2] in ('E7', 'E8') or b.startswith('E1')]
    assert writes == ['E70F60', 'E10801A0E39000200170017000B001A000100', 'E80F60']


def test_set_clock_reports_m8019_error():
    result = rtc.set_clock(Clock(error_after_write=True), dt.datetime(2026, 1, 1, 12))
    assert not result['ok'] and result['clock_error']


def test_hold_released_when_write_fails():
    cpu = Clock()
    def broken(data):
        raise ValueError('NAK')
    cpu.write_clock_registers = broken
    with pytest.raises(ValueError):
        rtc.set_clock(cpu, dt.datetime(2026, 1, 1))
    assert cpu.hold is False


def test_special_writes_refused_outside_clock():
    class NoIO(Session):
        def __init__(self):
            self.lock = threading.RLock()
        def exchange(self, tx):
            raise AssertionError('no I/O expected')
    s = NoIO()
    with pytest.raises(ValueError):
        s.force_special(8037, True)
    with pytest.raises(ValueError):
        s.write_clock_registers(bytes(12))


def run_cli(monkeypatch, argv):
    monkeypatch.setattr(sys, 'argv', ['fx3u', *argv])
    cli.main()


def test_cli_read_dry_run_and_adjust(monkeypatch, tmp_path, capsys):
    cpu = Clock()
    monkeypatch.setattr(Session, 'open', lambda *a: cpu)
    run_cli(monkeypatch, ['rtc-read', '--port', 'M', '--wire-log', str(tmp_path / 'r.jsonl')])
    assert json.loads(capsys.readouterr().out)['datetime'] == '2026-11-23T23:01:54'
    run_cli(monkeypatch, ['rtc-set', '--port', 'M', '--wire-log', str(tmp_path / 'd.jsonl'),
                          '--time', '2026-12-24T18:00:00'])
    out = json.loads(capsys.readouterr().out)
    assert out['dry_run'] and out['frames'][0] == 'E70F60' and bytes(cpu.registers) == BENCH
    run_cli(monkeypatch, ['rtc-set', '--port', 'M', '--wire-log', str(tmp_path / 'a.jsonl'),
                          '--adjust', '600', '--execute'])
    out = json.loads(capsys.readouterr().out)
    assert out['ok'] and out['after']['datetime'].startswith('2026-11-23T23:11:5')


@pytest.mark.parametrize('year', [100, 1979])
def test_decode_refuses_impossible_year(year):
    raw = bytearray(BENCH)
    raw[10:12] = year.to_bytes(2, 'little')
    with pytest.raises(rtc.ClockError):
        rtc.decode(bytes(raw))


@pytest.mark.parametrize('text', ['2026-12-24T18:00:00+01:00', 'tomorrow', '2100-01-01T00:00:00'])
def test_cli_time_checked_before_port(monkeypatch, tmp_path, capsys, text):
    def no_port(*a):
        raise AssertionError('port opened')
    monkeypatch.setattr(Session, 'open', no_port)
    with pytest.raises(SystemExit):
        run_cli(monkeypatch, ['rtc-set', '--port', 'M', '--wire-log', str(tmp_path / 'w.jsonl'),
                              '--time', text])
    assert json.loads(capsys.readouterr().out)['ok'] is False
    assert not (tmp_path / 'w.jsonl').exists()


@pytest.mark.parametrize('release_fails', [False, True])
def test_hold_ack_lost_preserves_error_and_release_result(release_fails):
    cpu = Clock()
    force = cpu.force_special
    def fault(number, on):
        if not on and release_fails:
            raise OSError('release failed')
        force(number, on)
        if on:
            raise TimeoutError('hold ACK lost')
    cpu.force_special = fault
    with pytest.raises(TimeoutError, match='hold ACK lost') as err:
        rtc.set_clock(cpu, dt.datetime(2026, 1, 1))
    assert err.value.release['state'] == ('unknown' if release_fails else 'released')
    assert cpu.hold is release_fails


def test_wrong_weekday_fails_verification():
    cpu = Clock()
    write = cpu.write_clock_registers
    cpu.write_clock_registers = lambda data: write(data[:-2] + bytes(2))
    result = rtc.set_clock(cpu, dt.datetime(2026, 1, 1))
    assert not result['after']['weekday_ok'] and not result['ok']
