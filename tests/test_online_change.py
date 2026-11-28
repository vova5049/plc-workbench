"""Online program change (FC block replace) against a fake CPU that moves the program."""
import threading

import pytest

from fx3u import online
from fx3u.client import Session, frame
from fx3u.experimental_codec import assemble, parse_il

SIZE, BASE = 96, 0x1805C


def image(text):
    data, _ = assemble(parse_il(text))
    return data + b'\xff' * (SIZE - len(data))


BASE_IL = 'LD M0\nOUT M1\nLD M2\nMOV K234 D101\nEND'
PLUS_IL = 'LD M0\nOUT M1\nLD M2\nMOV K234 D101\nLD M8000\nOUT M255\nEND'


class Cpu(Session):
    def __init__(self, data, ignore_fc=False, fail_after_fc=0):
        self.lock = threading.RLock()
        self.memory, self.frames, self.ignore_fc = bytearray(data), [], ignore_fc
        self.fail_after_fc, self.fc_count = fail_after_fc, 0
        self._program_size = SIZE

    def image(self):
        if self.fail_after_fc and self.fc_count >= self.fail_after_fc:
            raise OSError('port lost')
        return bytes(self.memory)

    def exchange(self, tx):
        body = tx[1:-3].decode()
        self.frames.append(body)
        if body == 'F8':
            return frame(f'{BASE + online.end_offset(bytes(self.memory)):05X}')
        if body.startswith('F501069'):
            return frame('0')
        if body.startswith('E0'):
            off, count = int(body[2:7], 16) - BASE, int(body[7:9], 16)
            return frame(self.memory[off:off + count].hex().upper())
        if self.fail_after_fc and self.fc_count >= self.fail_after_fc:
            raise OSError('port lost')
        if body.startswith('FC'):
            self.fc_count += 1
            off, old, new = int(body[2:7], 16) - BASE, int(body[7:11], 16), int(body[11:15], 16)
            data = bytes.fromhex(body[15:])
            assert len(data) == new
            if not self.ignore_fc:
                rest = self.memory[off + old:]
                self.memory[off:] = (data + rest)[:SIZE - off].ljust(SIZE - off, b'\xff')
            return b'\x06'
        raise AssertionError(body)

    def running(self):
        return True

    def diagnostics(self):
        return {'lowest_error_relay': None}


def test_plan_matches_gx_frame_shape():
    change, _ = online.plan(image(BASE_IL), image(PLUS_IL))
    # GX: the block starts one instruction before END and keeps END inside
    assert change['old'].endswith('0f00') and change['new'].endswith('ffc80f00')
    assert len(bytes.fromhex(change['new'])) - len(bytes.fromhex(change['old'])) == 4
    back, _ = online.plan(image(PLUS_IL), image(BASE_IL))
    assert back['old'] == change['new'] and back['new'] == change['old']


def test_plan_refuses_identical_undecodable_and_large():
    with pytest.raises(online.OnlineChangeRefused):
        online.plan(image(BASE_IL), image(BASE_IL))
    with pytest.raises(online.OnlineChangeRefused):
        online.plan(image(BASE_IL), b'\x00\x99' * (SIZE // 2))
    big = 'LD M0\nOUT M1\n' + 'LD M8000\nOUT M255\n' * 20 + 'END'
    with pytest.raises(online.OnlineChangeRefused):
        online.plan(image(BASE_IL), image(big))


def test_middle_change_replaces_only_changed_instruction():
    other = image('LD M0\nOUT M5\nLD M2\nMOV K234 D101\nEND')
    change, _ = online.plan(image(BASE_IL), other)
    assert change['offset'] == 2 and len(bytes.fromhex(change['old'])) == 2


def test_execute_forward_and_back(tmp_path):
    base, plus = image(BASE_IL), image(PLUS_IL)
    cpu = Cpu(base)
    assert online.execute(cpu, online.digest(base), plus, tmp_path / 'a')['ok'] and cpu.image() == plus
    assert online.execute(cpu, online.digest(plus), base, tmp_path / 'b')['ok'] and cpu.image() == base
    assert not any(f.startswith(('E1', 'E7', 'E8')) for f in cpu.frames)   # no STOP, no E1


def test_execute_refuses_other_live_program(tmp_path):
    with pytest.raises(online.OnlineChangeRefused):
        online.execute(Cpu(image(BASE_IL)), '00' * 32, image(PLUS_IL), tmp_path / 'a')


def test_ignored_frame_reported_without_change(tmp_path):
    base = image(BASE_IL)
    cpu = Cpu(base, ignore_fc=True)
    report = online.execute(cpu, online.digest(base), image(PLUS_IL), tmp_path / 'a')
    assert not report['ok'] and report['after_matches_target'] and cpu.image() == base


def test_replace_range_checked_before_io():
    cpu = Cpu(image(BASE_IL))
    for args in ((1, 2, b'\x00\x00'), (0, 2, bytes(66)), (0, 0, b'\x00\x00')):
        with pytest.raises(ValueError):
            cpu.replace_program(*args)
    with pytest.raises(ValueError):
        cpu.status_bit(8037)
    assert cpu.frames == []


def test_ignored_frame_is_not_reported_as_rolled_back(tmp_path):
    base = image(BASE_IL)
    report = online.execute(Cpu(base, ignore_fc=True), online.digest(base), image(PLUS_IL),
                            tmp_path / 'a')
    assert not report['rolled_back'] and report['read_errors'] == {}


def test_report_written_when_link_fails_after_change(tmp_path):
    base = image(BASE_IL)
    cpu = Cpu(base, fail_after_fc=1)
    report = online.execute(cpu, online.digest(base), image(PLUS_IL), tmp_path / 'a')
    assert not report['ok'] and not report['rolled_back']
    assert report['after_sha256'] is None and report['after_matches_target'] is None
    assert {'rollback', 'after'} <= set(report['read_errors'])
    assert (tmp_path / 'a' / 'report.json').exists()
    assert not (tmp_path / 'a' / 'after.bin').exists()


def test_frame_uses_client_base():
    from fx3u import client
    change, _ = online.plan(image(BASE_IL), image(PLUS_IL))
    assert change['frame'].startswith(f"FC{client.BASE + change['offset']:05X}")


def test_reverse_ack_requires_verified_image_and_end(tmp_path):
    base = image(BASE_IL)
    cpu = Cpu(base)
    def damaged_image():
        data = bytes(cpu.memory)
        return data[:-1] + bytes(1) if cpu.fc_count else data
    cpu.image = damaged_image
    report = online.execute(cpu, online.digest(base), image(PLUS_IL), tmp_path / 'a')
    assert report['rollback_attempted'] and report['rollback_acknowledged']
    assert not report['rollback_verified'] and not report['rolled_back']


def test_interrupt_after_fc_recovers_and_reraises(tmp_path):
    import json
    base = image(BASE_IL)
    cpu = Cpu(base)
    def interrupted(number):
        if cpu.fc_count == 1:
            raise KeyboardInterrupt
        return False
    cpu.status_bit = interrupted
    with pytest.raises(KeyboardInterrupt):
        online.execute(cpu, online.digest(base), image(PLUS_IL), tmp_path / 'a')
    assert json.loads((tmp_path / 'a/report.json').read_text())['rollback_verified']
    assert cpu.image() == base


def test_stopped_cpu_refused_before_fc(tmp_path):
    cpu = Cpu(image(BASE_IL))
    cpu.running = lambda: False
    with pytest.raises(online.OnlineChangeRefused):
        online.execute(cpu, online.digest(cpu.image()), image(PLUS_IL), tmp_path / 'a')
    assert cpu.fc_count == 0


@pytest.mark.parametrize('mode,relay,ok', [(False, 8061, False), (True, 8062, False), (True, 8061, True)])
def test_result_checks_run_and_new_diagnostics(tmp_path, mode, relay, ok):
    cpu = Cpu(image(BASE_IL))
    cpu.running = lambda: mode if cpu.fc_count else True
    cpu.diagnostics = lambda: {'lowest_error_relay': relay if cpu.fc_count else 8061}
    report = online.execute(cpu, online.digest(cpu.image()), image(PLUS_IL), tmp_path / 'a')
    assert report['program_verified'] and report['ok'] is ok
    assert report['diagnostics_before']['lowest_error_relay'] == 8061
    assert report['diagnostics_after']['lowest_error_relay'] == relay


def test_preflight_failure_saved(tmp_path):
    import json
    with pytest.raises(online.OnlineChangeRefused):
        online.execute(Cpu(image(BASE_IL)), '', image(PLUS_IL), tmp_path / 'a')
    report = json.loads((tmp_path / 'a/report.json').read_text())
    assert report['status'] == 'refused' and not report['rollback_attempted']


def test_rollback_requires_original_end_even_with_matching_bytes(tmp_path):
    cpu = Cpu(image(BASE_IL))
    original_end = cpu.program_end
    def wrong_end():
        if cpu.fc_count == 2:
            return original_end() + 2
        return original_end()
    cpu.program_end = wrong_end
    def status(number):
        if cpu.fc_count == 1:
            raise OSError('status read failed')
        return False
    cpu.status_bit = status
    report = online.execute(cpu, online.digest(cpu.image()), image(PLUS_IL), tmp_path / 'a')
    assert report['after_matches_target'] and report['rollback_acknowledged']
    assert not report['rollback_verified']


def test_cli_refusal_saves_report_before_connection(monkeypatch, tmp_path, capsys):
    import json
    import sys
    from fx3u import cli
    monkeypatch.setattr(sys, 'argv', ['fx3u', 'online-change', str(tmp_path / 'missing'),
                                     '--expected-sha256', '0', '--port', 'fake', '--wire-log',
                                     str(tmp_path / 'log'), '--out-dir', str(tmp_path / 'out'), '--execute'])
    monkeypatch.setattr(Session, 'open', lambda *args: pytest.fail('Unexpected connection attempt'))
    with pytest.raises(SystemExit):
        cli.main()
    assert not json.loads(capsys.readouterr().out)['ok']
    assert json.loads((tmp_path / 'out/report.json').read_text())['status'] == 'refused'
