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
    def __init__(self, data, ignore_fc=False):
        self.lock = threading.RLock()
        self.memory, self.frames, self.ignore_fc = bytearray(data), [], ignore_fc
        self._program_size = SIZE

    def image(self):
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
        if body.startswith('FC'):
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
