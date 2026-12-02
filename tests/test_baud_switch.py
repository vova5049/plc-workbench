"""115200 on the programming port: the GX sequence replayed by Session._switch_high (host model only)."""
from unittest.mock import patch

import pytest

from fx3u import client
from fx3u.client import Session, frame

KNOWN_GUARD, KNOWN_KEY = 'E5338A94', 'D02B0804'


class Cpu:
    """A CPU on a serial line: answers only at its own speed; switches after a correct key and A5."""

    def __init__(self, guard=KNOWN_GUARD, speed=9600, follows=True):
        self.guard, self.speed, self.follows = guard, speed, follows
        self.baudrate = 9600
        self.dtr = self.rts = False
        self.out = bytearray()
        self.writes, self.key = [], None

    def reset_input_buffer(self):
        self.out.clear()

    def write(self, tx):
        tx = bytes(tx)
        self.writes.append(tx)
        if self.baudrate != self.speed:
            self.out += b'\xfe'  # wrong speed: garbage
            return len(tx)
        if tx == b'\x05':
            self.out += b'\x06'
        elif tx == frame('00E0202'):
            self.out += frame('F75E')
        elif tx == frame('E000EE804'):
            self.out += frame(self.guard)
        elif tx.startswith(frame('E100EEC04')[:10]):
            self.key = tx[10:18].decode()
            self.out += b'\x06'
        elif tx == frame('A5'):
            self.out += b'\x06'
            if self.follows and self.key == client.baud_key(bytes.fromhex(self.guard)).hex().upper():
                self.speed = 115200
        else:
            self.out += b'\x15'
        return len(tx)

    def read(self, n):
        data = bytes(self.out[:n])
        del self.out[:n]
        return data


@pytest.fixture(autouse=True)
def no_hardware():
    with patch.object(client, '_apply_dcb', lambda port: None), patch.object(client.time, 'sleep', lambda s: None):
        yield


def test_switch_with_known_pair_reaches_115200():
    cpu = Cpu()
    s = Session(cpu)
    assert s._switch_high() == 'switched to 115200 (GX sequence)'
    assert s.baudrate == 115200 and cpu.baudrate == 115200 and cpu.key == KNOWN_KEY
    assert s.read(0x0E02, 2) == bytes.fromhex('f75e')


def test_key_function_reproduces_every_pair_seen_from_gx():
    assert all(client.baud_key(g) == k for g, k in client.BAUD_PAIRS.items())
    assert client.baud_key(bytes.fromhex('21c3bb8d')) == bytes.fromhex('632bbce4')


def test_cpu_that_does_not_follow_ends_at_a_confirmed_9600():
    cpu = Cpu(follows=False)
    s = Session(cpu)
    assert s._switch_high() == 'switch to 115200 failed, back at 9600'
    assert s.baudrate == 9600 and not s.sync_uncertain
    assert s.read(0x0E02, 2) == bytes.fromhex('f75e')


def test_probe_finds_a_cpu_already_at_115200_and_rejects_a_wrong_speed():
    s = Session(Cpu(speed=115200))
    assert s._probe(115200) and s.baudrate == 115200
    slow = Session(Cpu(speed=9600))
    assert not slow._probe(115200) and not slow.sync_uncertain


def test_readback_bound_follows_the_speed():
    assert client.image_readback_lower_bound(32000, 115200)['response_data_min_seconds'] == pytest.approx(5.556, 0.01)


def test_probe_survives_a_foreign_reply_on_a_shared_line():
    cpu = Cpu(speed=115200)
    s = Session(cpu)
    s._set_speed(115200)
    cpu.out += frame('000000')  # the end of a reply to the node, before our ACK
    real_write = cpu.write
    first = [True]

    def write(tx):
        if first[0]:
            first[0] = False
            cpu.writes.append(bytes(tx))
            return len(tx)  # the CPU was busy with the node: no ACK for this ENQ
        return real_write(tx)
    cpu.write = write
    assert s._probe(115200)


def test_third_known_pair():
    cpu = Cpu(guard='3070BFA2')
    s = Session(cpu)
    s._switch_high()
    assert cpu.key == '859CB82C'


def test_second_known_header_is_qualified_and_others_refused(monkeypatch):
    from fx3u import layout
    header = bytes(range(92))
    monkeypatch.setattr(layout, 'OBSERVED_16K_D200_511', layout.ProgramLayout(
        name='d200', base=layout.OBSERVED_16K_D200_511.base, capacity=32000,
        static_header_sha256=layout.static_header_digest(header)))
    assert layout.qualify_program_header(header).name == 'd200'
    with pytest.raises(ValueError):
        layout.qualify_program_header(bytes(92))
