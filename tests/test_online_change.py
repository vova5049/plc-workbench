"""Online program change: plan rules and execution against a fake program memory."""
import threading

import pytest

from fx3u import online
from fx3u.client import Session, frame
from fx3u.experimental_codec import assemble, parse_il

SIZE = 64


def image(text):
    data, _ = assemble(parse_il(text))
    return data + b'\xff' * (SIZE - len(data))


BASE_IL = 'LD M0\nOUT M1\nLD M2\nOUT M3\nEND'
PLUS_IL = 'LD M0\nOUT M1\nLD M2\nOUT M3\nLD M8000\nOUT M255\nEND'


class Program(Session):
    def __init__(self, data, corrupt_after=None):
        self.lock = threading.RLock()
        self.memory, self.writes, self.corrupt_after = bytearray(data), [], corrupt_after
        self._program_size = SIZE

    def image(self):
        return bytes(self.memory)

    def exchange(self, tx):
        body = tx[1:-3].decode()
        if body == 'E0180005C':
            return frame((b'\x08\x00\x34\x12' + bytes(88)).hex().upper())
        if body.startswith('E0'):
            off, count = int(body[2:7], 16) - 0x1805C, int(body[7:9], 16)
            return frame(self.memory[off:off + count].hex().upper())
        if body.startswith('E1'):
            off, count = int(body[2:7], 16) - 0x1805C, int(body[7:9], 16)
            data = bytes.fromhex(body[9:])
            self.writes.append((off, data))
            if self.corrupt_after is not None and len(self.writes) == self.corrupt_after:
                data = bytes(len(data))
            self.memory[off:off + count] = data
            return b'\x06'
        raise AssertionError(body)

    def running(self):
        return True

    def diagnostics(self):
        return {'lowest_error_relay': None}


def test_plan_appends_rung_as_one_executed_patch():
    change, _ = online.plan(image(BASE_IL), image(PLUS_IL))
    assert change['atomic'] and len(change['patches']) == 1 and change['patches'][0]['executed']
    assert change['new_end_offset'] > change['old_end_offset']


def test_plan_refuses_two_executed_patches_unless_allowed():
    other = image('LD M5\nOUT M1\nLD M2\nOUT M6\nEND')
    with pytest.raises(online.OnlineChangeRefused):
        online.plan(image(BASE_IL), other)
    change, _ = online.plan(image(BASE_IL), other, allow_non_atomic=True)
    assert not change['atomic']


def test_plan_writes_unexecuted_words_first_and_splits_by_five_words():
    long_il = 'LD M0\nOUT M1\nLD M2\nOUT M3\n' + 'LD M8000\nOUT M255\n' * 6 + 'END'
    change, _ = online.plan(image(BASE_IL), image(long_il))
    flags = [p['executed'] for p in change['patches']]
    assert flags[-1] and not any(flags[:-1])
    assert all(len(bytes.fromhex(p['new'])) <= 10 for p in change['patches'])


def test_plan_refuses_identical_and_undecodable():
    with pytest.raises(online.OnlineChangeRefused):
        online.plan(image(BASE_IL), image(BASE_IL))
    with pytest.raises(online.OnlineChangeRefused):
        online.plan(image(BASE_IL), b'\x00\x99' * (SIZE // 2))


def test_execute_and_revert(tmp_path):
    base, plus = image(BASE_IL), image(PLUS_IL)
    cpu = Program(base)
    report = online.execute(cpu, online.digest(base), plus, tmp_path / 'a')
    assert report['ok'] and cpu.image() == plus and report['patches_written'] == 1
    report = online.execute(cpu, online.digest(plus), base, tmp_path / 'b')
    assert report['ok'] and cpu.image() == base


def test_execute_refuses_other_live_program(tmp_path):
    with pytest.raises(online.OnlineChangeRefused):
        online.execute(Program(image(BASE_IL)), '00' * 32, image(PLUS_IL), tmp_path / 'a')


def test_execute_rolls_back_on_readback_mismatch(tmp_path):
    base = image(BASE_IL)
    cpu = Program(base, corrupt_after=1)
    report = online.execute(cpu, online.digest(base), image(PLUS_IL), tmp_path / 'a')
    assert not report['ok'] and report['rolled_back'] and cpu.image() == base


def test_patch_range_checked_before_io():
    cpu = Program(image(BASE_IL))
    for offset, data in ((1, b'\x00\x00'), (0, bytes(12)), (SIZE - 2, bytes(4))):
        with pytest.raises(ValueError):
            cpu.write_program(offset, data)
    assert cpu.writes == []
