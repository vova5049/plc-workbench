"""Parameter decoding and read-only retain backup on synthetic FX3U-default headers."""
import json
import struct
import sys
import threading

import pytest

from fx3u import cli, params, retain
from fx3u.client import Session, frame

DEFAULT_LATCH = {'M': {'start': 500, 'end': 1023}, 'S': {'start': 500, 'end': 999},
                 'C16': {'start': 100, 'end': 199}, 'C32': {'start': 220, 'end': 255},
                 'D': {'start': 200, 'end': 511}}


def synthetic_header(latch=DEFAULT_LATCH, steps=8, title=b'BENCH'):
    data = bytearray(92)
    struct.pack_into('<HH', data, 0, steps, 0x1234)
    data[0x08:0x30] = b' ' * 8 + title.ljust(32, b' ')
    return params.encode_latch(bytes(data), latch)


def test_decode_default_ranges_and_raw_unmapped():
    info = params.decode_parameters(synthetic_header())
    assert info['latch'] == DEFAULT_LATCH
    assert info['memory_capacity_steps'] == 8000
    assert info['checksum_sum16'] == 0x1234
    assert info['title'] == 'BENCH'
    assert info['unmapped_hex'] == {'0x06': '00' * 2, '0x56': '00' * 6}
    assert info['protection_field']['blank'] and info['warnings'] == []
    assert info['ch1'] == {'configured': False, 'raw': 0}
    assert info['plc_system_1']['run_terminal_input'] is None
    assert info['evidence_level'] == 'static_layout_single_sample'


def test_decode_observed_word_encoding():
    # Word values as stored: M 0x800+n, S n, C 0xE00+n, D 2n.
    header = synthetic_header({**DEFAULT_LATCH, 'D': {'start': 100, 'end': 399}})
    assert header[0x30:0x44] == struct.pack('<10H', 0x09F4, 0x0BFF, 0x01F4, 0x03E7, 0x0E64,
                                           0x0EC7, 0x0EDC, 0x0EFF, 0x00C8, 0x031E)
    assert params.decode_parameters(header)['latch']['D'] == {'start': 100, 'end': 399}


@pytest.mark.parametrize('offset,value', [(0x30, 0x0000), (0x32, 0x0C00), (0x40, 0x00C9),
                                          (0x3C, 0x0E10), (0x42, 0x0002)])
def test_unknown_encodings_refused(offset, value):
    header = bytearray(synthetic_header())
    struct.pack_into('<H', header, offset, value)
    with pytest.raises(ValueError):
        params.decode_parameters(bytes(header))


def test_system_ch1_and_warnings():
    header = bytearray(synthetic_header())
    header[0x08:0x10] = b'KEYWORD1'
    struct.pack_into('<HH', header, 0x50, 0x1000 | 0x0300 | 0x80 | 0x5, 0x0089 | 0x0006)
    header[0x54:0x56] = bytes([3, 10])
    info = params.decode_parameters(bytes(header))
    system = info['plc_system_1']
    assert system['run_terminal_enabled'] and system['run_terminal_input'] == 'X5'
    assert system['modem_index'] == 3 and system['flag_bit12'] and not system['flag_bit14']
    ch1 = info['ch1']
    assert (ch1['data_bits'], ch1['parity'], ch1['stop_bits'], ch1['baud']) == (8, 'even', 2, 9600)
    assert (ch1['station_byte'], ch1['timeout_byte']) == (3, 10)
    assert not ch1['header'] and ch1['protocol'] == 'none' and ch1['control_line_code'] == 0
    assert len(info['warnings']) == 2 and not info['protection_field']['blank']
    assert info['protection_field']['state'] == 'other'
    assert info['protection_field']['hex'] is None


def test_ch1_high_byte_follows_d8120():
    header = bytearray(synthetic_header())
    # Computer link, RS-485, sum check, format 4, 9600 7E1: D8120 = 0xE086 (manual layout).
    struct.pack_into('<H', header, 0x52, 0xE086)
    ch1 = params.decode_parameters(bytes(header))['ch1']
    assert (ch1['protocol'], ch1['transmission_control'], ch1['sum_check']) == (
        'dedicated', 'format 4', True)
    assert (ch1['data_bits'], ch1['parity'], ch1['baud']) == (7, 'even', 9600)
    assert ch1['control_line_code'] == 0 and not ch1['terminator']


@pytest.mark.parametrize('raw,state', [(b' ' * 8, 'blank'), (b'0A1B2C3D', 'keyword_set'),
                                       (b'0a1b2c3d', 'other'), (b'0A1B2C3 ', 'other')])
def test_keyword_state_and_masking(raw, state):
    header = bytearray(synthetic_header())
    header[0x08:0x10] = raw
    info = params.decode_parameters(bytes(header))
    field = info['protection_field']
    assert field['state'] == state
    if state == 'keyword_set':
        assert field['hex'] is None and raw.hex() not in json.dumps(info)
        assert any('keyword is set' in w for w in info['warnings'])


def test_unknown_capacity_code_refused():
    header = bytearray(synthetic_header())
    struct.pack_into('<H', header, 0, 3)
    with pytest.raises(ValueError):
        params.decode_parameters(bytes(header))


def test_wrong_length_and_non_ascii_title_refused():
    with pytest.raises(ValueError):
        params.decode_parameters(bytes(91))
    header = bytearray(synthetic_header())
    header[0x10] = 0xFF
    with pytest.raises(ValueError):
        params.decode_parameters(bytes(header))


def test_plan_addresses_qualification_and_unsupported():
    spans, unsupported = retain.plan(params.decode_parameters(synthetic_header()))
    by = {s['kind']: s for s in spans}
    assert (by['D']['area'], by['D']['address'], by['D']['bytes']) == (0, 0x4000 + 400, 624)
    assert (by['M']['area'], by['M']['address'], by['M']['bytes']) == (0, 0x8800 + 62, 66)
    assert (by['S']['area'], by['S']['address'], by['S']['bytes']) == (0, 0x8CE0 + 62, 63)
    assert (by['C16']['area'], by['C16']['address'], by['C16']['bytes']) == (0, 0x0A00 + 200, 200)
    assert (by['C32']['area'], by['C32']['address'], by['C32']['bytes']) == ('legacy', 0x0C00 + 80, 144)
    small = retain.plan(params.decode_parameters(synthetic_header(
        {**DEFAULT_LATCH, 'D': {'start': 100, 'end': 127}, 'M': {'start': 8, 'end': 255}})))[0]
    assert {s['kind']: s['map'] for s in small}['D'] == 'qualified'
    assert {s['kind']: s['map'] for s in small}['M'] == 'qualified'
    assert unsupported == []
    assert (by['D_fixed']['address'], by['D_fixed']['bytes'], by['D_fixed']['map']) == (0x4400, 14976, 'qualified')
    assert (by['M_fixed']['address'], by['M_fixed']['bytes'], by['M_fixed']['area']) == (0x8880, 832, 0)
    assert (by['S_fixed']['address'], by['S_fixed']['bytes']) == (0x8D5D, 387)
    assert (by['R']['address'], by['R']['bytes'], by['R']['area']) == (0, 65536, 6)
    assert all(s['map'] == 'qualified' for s in spans)


class Memory(Session):
    """Answers legacy reads from a byte map; any write or mode command fails the test."""
    def __init__(self, header):
        self.lock = threading.RLock()
        self.header, self.reads = header, []
        self.memory = bytearray(0x2000)
        struct.pack_into('<I', self.memory, 0x0C00 + 4 * 55, 70000)
        self.extended = {0: bytearray(0x10000), 6: bytearray(0x10000)}
        struct.pack_into('<H', self.extended[0], 0x4000 + 2 * 210, 0xBEEF)
        self.extended[0][0x8800 + 500 // 8] |= 1 << (500 % 8)
        self.extended[0][0x8CE0 + 999 // 8] |= 1 << (999 % 8)
        struct.pack_into('<H', self.extended[0], 0x4000 + 2 * 7999, 4321)
        self.extended[0][0x8880] = 1
        self.extended[0][0x8CE0 + 4095 // 8] = 0x80
        struct.pack_into('<H', self.extended[6], 0, 12345)
        self.extended_reads = []

    def exchange(self, tx):
        if tx == frame('E0180005C'):
            return frame(self.header.hex().upper())
        raise AssertionError(tx)

    def read(self, addr, count):
        assert 1 <= count <= 254
        self.reads.append((addr, count))
        return bytes(self.memory[addr:addr + count])

    def read_device_area(self, addr, count, area=0):
        assert 1 <= count <= 254 and area in (0, 6)
        self.extended_reads.append((addr, count))
        return bytes(self.extended[area][addr:addr + count])

    def running(self):
        return True

    def close(self):
        pass


def test_dump_reads_only_and_decodes_values():
    session = Memory(synthetic_header())
    report, raw, header = retain.dump(session)
    values = report['values']
    assert values['D210'] == 0xBEEF and values['D200'] == 0
    assert values['M500'] == 1 and values['M501'] == 0 and 'M499' not in values
    assert values['S999'] == 1 and values['S500'] == 0
    assert values['C255'] == 70000 and 'C219' not in values
    assert values['D7999'] == 4321 and values['D512'] == 0
    assert values['M1024'] == 1 and values['M7679'] == 0
    assert values['S4095'] == 1 and values['S1000'] == 0 and values['R0'] == 12345
    assert len(values) == 312 + 524 + 500 + 100 + 36 + 7488 + 6656 + 3096 + 32768 + 10
    assert all(count <= 254 for _, count in session.extended_reads)
    assert all(count <= 254 for _, count in session.reads)
    assert report['scope'] == 'read-only' and len(raw['D']) == 624


def test_compare_reports_changes_and_ranges():
    before = retain.dump(Memory(synthetic_header()))[0]
    after = json.loads(json.dumps(before))
    assert retain.compare(before, after)['match']
    after['values']['D210'] = 1
    result = retain.compare(before, after)
    assert not result['match'] and result['changed'] == {'D210': {'before': 0xBEEF, 'after': 1}}
    after['parameters']['latch']['D']['end'] = 400
    assert not retain.compare(before, after)['latch_ranges_equal']


def run_cli(monkeypatch, argv):
    monkeypatch.setattr(sys, 'argv', ['fx3u', *argv])
    cli.main()


def test_cli_offline_and_live_read_only(monkeypatch, tmp_path, capsys):
    header = synthetic_header()
    (tmp_path / 'h.bin').write_bytes(header)
    run_cli(monkeypatch, ['params-decode', str(tmp_path / 'h.bin')])
    assert json.loads(capsys.readouterr().out)['latch'] == DEFAULT_LATCH

    session = Memory(header)
    monkeypatch.setattr(Session, 'open', lambda *args: session)
    run_cli(monkeypatch, ['params', '--port', 'MOCK', '--wire-log', str(tmp_path / 'p.jsonl'),
                          '--out-dir', str(tmp_path / 'p')])
    assert json.loads(capsys.readouterr().out)['title'] == 'BENCH'
    assert (tmp_path / 'p' / 'header.bin').read_bytes() == header

    for name in ('a', 'b'):
        run_cli(monkeypatch, ['retain-dump', '--port', 'MOCK', '--wire-log', str(tmp_path / f'{name}.jsonl'),
                              '--out-dir', str(tmp_path / name)])
        assert json.loads(capsys.readouterr().out)['values'] == 1472 + 7488 + 6656 + 3096 + 32768 + 10
    run_cli(monkeypatch, ['retain-compare', str(tmp_path / 'a' / 'retain.json'), str(tmp_path / 'b' / 'retain.json')])
    assert json.loads(capsys.readouterr().out)['match']


def test_cli_params_unknown_encoding_exits_nonzero(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(Session, 'open', lambda *args: Memory(bytes(92)))
    with pytest.raises(SystemExit) as exc:
        run_cli(monkeypatch, ['params', '--port', 'MOCK', '--wire-log', str(tmp_path / 'p.jsonl')])
    assert exc.value.code == 2
    assert json.loads(capsys.readouterr().out)['decoded'] is False


def test_cli_retain_dump_refuses_before_creating_out_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(Session, 'open', lambda *args: Memory(bytes(92)))
    with pytest.raises(SystemExit) as exc:
        run_cli(monkeypatch, ['retain-dump', '--port', 'MOCK', '--wire-log',
                              str(tmp_path / 'r.jsonl'), '--out-dir', str(tmp_path / 'out')])
    assert exc.value.code == 2 and not (tmp_path / 'out').exists()


def test_qualified_bounds_and_beyond():
    spans = retain.plan(params.decode_parameters(synthetic_header(
        {**DEFAULT_LATCH, 'D': {'start': 100, 'end': 399}})))[0]
    assert all(s['map'] == 'qualified' for s in spans)
    default = {s['kind']: s['map'] for s in retain.plan(params.decode_parameters(synthetic_header()))[0]}
    assert default['D'] == 'qualified'


class HandshakePort:
    def __init__(self, replies):
        self.replies, self.dtr, self.rts, self.written = list(replies), False, False, []

    def write(self, data):
        self.written.append(data)
        return len(data)

    def read(self, n):
        return self.replies.pop(0) if self.replies else b''


@pytest.mark.parametrize('replies,ok', [([b'\x06'], True), ([b'\x15', b'\x06'], True),
                                        ([b'\x15', b'\x15', b'\x06'], True),
                                        ([b'\x15', b'\x15', b'\x15', b'\x06'], False)])
def test_handshake_retries_once_after_nak(replies, ok):
    session = Session(HandshakePort(replies))
    if ok:
        session.handshake(retry_delay=0)
    else:
        with pytest.raises(ValueError):
            session.handshake(retry_delay=0)
    assert len(session.port.written) == min(len(replies), 3)


@pytest.mark.parametrize('reply', [b'\x41', b'\x00'])
def test_handshake_does_not_retry_other_bytes(reply):
    session = Session(HandshakePort([reply, b'\x06']))
    with pytest.raises(ValueError, match='unexpected reply'):
        session.handshake(retry_delay=0)
    assert len(session.port.written) == 1


@pytest.mark.parametrize('addr,count', [(0x84F4, 1), (0x84F0, 5), (0x87FE, 2), (0x99C9, 2), (0, 0), (0, 255), (-1, 2)])
def test_extended_area_window_refused_before_io(addr, count):
    class NoIO(Session):
        def __init__(self):
            self.lock = threading.RLock()

        def exchange(self, tx):
            raise AssertionError('no I/O expected')
    with pytest.raises(ValueError):
        NoIO().read_device_area(addr, count)


def test_extended_area_codes_refused_before_io():
    class NoIO(Session):
        def __init__(self):
            self.lock = threading.RLock()

        def exchange(self, tx):
            raise AssertionError('no I/O expected')
    for area in (1, 5, 7):
        with pytest.raises(ValueError):
            NoIO().read_device_area(0, 2, area)


def test_retain_ranges_lists_parameter_and_fixed_ranges(tmp_path, capsys):
    info = retain.ranges(params.decode_parameters(synthetic_header()))
    rows = {(r['device'], r['start'], r['end'], r['source']) for r in info['ranges']}
    assert ('D', 200, 511, 'parameters') in rows and ('C', 220, 255, 'parameters') in rows
    assert {('D', 512, 7999, 'fixed'), ('M', 1024, 7679, 'fixed'), ('S', 1000, 4095, 'fixed'),
            ('R', 0, 32767, 'fixed'), ('T', 246, 255, 'fixed')} <= rows
    t = next(r for r in info['ranges'] if r['device'] == 'T')
    assert t['map'] == 'qualified'
    by = {s['kind']: s for s in retain.plan(params.decode_parameters(synthetic_header()))[0]}
    assert (by['T_retentive']['area'], by['T_retentive']['address'], by['T_retentive']['bytes']) == (0, 0x1000 + 492, 20)
    assert info['battery_less_drive'] is False
    header = tmp_path / 'header.bin'
    header.write_bytes(synthetic_header())
    import sys
    from fx3u import cli
    argv = sys.argv
    sys.argv = ['fx3u', 'retain-ranges', '--header', str(header)]
    try:
        cli.main()
    finally:
        sys.argv = argv
    assert json.loads(capsys.readouterr().out)['ranges'][0]['source'] == 'parameters'


def _dump_dir(tmp_path, name, session):
    report, raw, header = retain.dump(session)
    d = tmp_path / name
    d.mkdir()
    (d / 'retain.json').write_text(json.dumps(report))
    for kind, data in raw.items():
        (d / f'{kind}.bin').write_bytes(data)
    return d


def test_restore_plan_writes_only_changed_bytes(tmp_path):
    backup_dir = _dump_dir(tmp_path, 'backup', Memory(synthetic_header()))
    now = Memory(synthetic_header())
    struct.pack_into('<H', now.extended[0], 0x4000 + 2 * 210, 7)        # D210 changed
    now.extended[0][0x8800 + 500 // 8] = 0b0000_1000                     # M500 off, M499 on (not retentive)
    struct.pack_into('<H', now.extended[6], 2 * 300, 99)                # R300 changed
    struct.pack_into('<I', now.memory, 0x0C00 + 4 * 55, 1)              # C255 changed
    current_dir = _dump_dir(tmp_path, 'current', now)
    backup, _ = retain.load_dir(backup_dir)
    current, raw = retain.load_dir(current_dir)
    result = retain.restore_plan(backup, current, raw)
    by = {w['kind']: w for w in result['writes']}
    assert set(by) == {'D', 'M', 'R', 'C32'} and result['changed_values'] == 4
    assert by['D']['command'] == f'E10{0x4000 + 420:04X}02EFBE'
    assert by['M']['command'] == f'E10{0x8800 + 62:04X}0118'  # M499 keeps current ON, M500 back ON
    assert by['R']['command'] == f'E16{600:04X}020000' and by['R']['devices'] == ['R300']
    assert by['C32']['command'] == f'1{0x0C00 + 220:04X}0470110100'
    assert result['scope'] == 'plan-only' and result['unqualified_frames'] == 0
    assert all(w['write_qualified'] for w in result['writes'])


def test_restore_plan_refuses_other_latch_ranges(tmp_path):
    backup_dir = _dump_dir(tmp_path, 'b', Memory(synthetic_header()))
    current_dir = _dump_dir(tmp_path, 'c', Memory(synthetic_header({**DEFAULT_LATCH, 'D': {'start': 100, 'end': 399}})))
    with pytest.raises(ValueError):
        retain.restore_plan(retain.load_dir(backup_dir)[0], *retain.load_dir(current_dir))


def test_restore_plan_splits_long_runs_on_word_boundaries(tmp_path):
    backup_dir = _dump_dir(tmp_path, 'b', Memory(synthetic_header()))
    now = Memory(synthetic_header())
    for n in range(100):
        struct.pack_into('<H', now.extended[6], 2 * n, n + 1)
    current_dir = _dump_dir(tmp_path, 'c', now)
    result = retain.restore_plan(retain.load_dir(backup_dir)[0], *retain.load_dir(current_dir))
    rw = [w for w in result['writes'] if w['kind'] == 'R']
    assert [len(w['data_hex']) // 2 for w in rw] == [64, 64, 64, 8]
    assert all(w['address'] % 2 == 0 for w in rw) and sum(len(w['devices']) for w in rw) == 100


class WritableMemory(Memory):
    """Memory with qualified extended writes, RUN/STOP state and fault injection."""
    def __init__(self, header, fail_write_at=None, corrupt_readback=False):
        super().__init__(header)
        self.run, self.log, self.fail_write_at, self.corrupt = True, [], fail_write_at, corrupt_readback
        self.writes = 0

    def running(self):
        return self.run

    def set_running(self, run):
        self.log.append('RUN' if run else 'STOP')
        self.run = run

    def write_device_area(self, addr, data, area, *, allow_unqualified=False):
        assert not self.run, 'write in RUN'
        self.writes += 1
        if self.fail_write_at == self.writes:
            raise ValueError('NAK/unexpected reply: 15')
        self.log.append(('W', area, addr, bytes(data)))
        self.extended[area][addr:addr + len(data)] = data

    def write_legacy_counter32(self, addr, data):
        assert not self.run, 'write in RUN'
        lo, hi = Session.LEGACY_WRITE_WINDOW
        assert lo <= addr and addr + len(data) <= hi
        self.log.append(('L', addr, bytes(data)))
        self.memory[addr:addr + len(data)] = data

    def read_device_area(self, addr, count, area=0):
        data = super().read_device_area(addr, count, area)
        if self.corrupt and self.log and self.log[-1][0] == 'W' and self.log[-1][2] == addr:
            self.corrupt = False
            return bytes([data[0] ^ 1]) + data[1:]
        return data


def _changed_cpu(**kw):
    cpu = WritableMemory(synthetic_header(), **kw)
    struct.pack_into('<H', cpu.extended[0], 0x4000 + 2 * 210, 7)
    struct.pack_into('<H', cpu.extended[6], 2 * 300, 99)
    return cpu


def test_restore_executes_in_stop_and_returns_to_run(tmp_path):
    backup, _ = retain.load_dir(_dump_dir(tmp_path, 'b', Memory(synthetic_header())))
    cpu = _changed_cpu()
    report = retain.restore(cpu, backup, tmp_path / 'r', execute=True)
    assert report['ok'] and report['final_cpu_mode'] == 'RUN' and report['changed_values'] == 2
    assert cpu.log[0] == 'STOP' and cpu.log[-1] == 'RUN' and sum(e[0] == 'W' for e in cpu.log[1:-1]) == 2
    assert struct.unpack_from('<H', cpu.extended[0], 0x4000 + 420)[0] == 0xBEEF
    assert (tmp_path / 'r' / 'before' / 'retain.json').exists() and 'stop_seconds' in report


def test_restore_dry_run_writes_nothing(tmp_path):
    backup, _ = retain.load_dir(_dump_dir(tmp_path, 'b', Memory(synthetic_header())))
    cpu = _changed_cpu()
    report = retain.restore(cpu, backup, tmp_path / 'r')
    assert report['ok'] and not report['executed'] and cpu.log == [] and report['write_frames'] == 2
    assert json.loads((tmp_path / 'r' / 'plan.json').read_text())['writes'][0]['before_hex']


def test_restore_refuses_unqualified_frames_before_writing(tmp_path, monkeypatch):
    backup, _ = retain.load_dir(_dump_dir(tmp_path, 'b', Memory(synthetic_header())))
    cpu = _changed_cpu()
    monkeypatch.setattr(Session, 'QUALIFIED_WRITE_FAMILIES', {'D'})
    with pytest.raises(ValueError, match='not hardware-qualified'):
        retain.restore(cpu, backup, tmp_path / 'r', execute=True)
    assert cpu.log == []


def test_restore_writes_32bit_counter_through_legacy_window(tmp_path):
    backup, _ = retain.load_dir(_dump_dir(tmp_path, 'b', Memory(synthetic_header())))
    cpu = _changed_cpu()
    struct.pack_into('<I', cpu.memory, 0x0C00 + 4 * 55, 1)
    report = retain.restore(cpu, backup, tmp_path / 'r', execute=True)
    assert report['ok'] and struct.unpack_from('<I', cpu.memory, 0x0C00 + 4 * 55)[0] == 70000
    assert ('L', 0x0C00 + 220, struct.pack('<I', 70000)) in cpu.log


@pytest.mark.parametrize('fault', [{'fail_write_at': 2}, {'corrupt_readback': True}])
def test_restore_failure_recovers_before_values_and_run(tmp_path, fault):
    backup, _ = retain.load_dir(_dump_dir(tmp_path, 'b', Memory(synthetic_header())))
    cpu = _changed_cpu(**fault)
    before = {a: bytes(m) for a, m in cpu.extended.items()}
    report = retain.restore(cpu, backup, tmp_path / 'r', execute=True)
    assert not report['ok'] and report['recovery'] == 'before bytes of written frames restored'
    assert report['final_cpu_mode'] == 'RUN' and cpu.log[0] == 'STOP' and cpu.log[-1] == 'RUN'
    assert {a: bytes(m) for a, m in cpu.extended.items()} == before


def test_write_device_area_refuses_outside_qualified_windows():
    class NoIO(Session):
        def __init__(self):
            self.lock = threading.RLock()

        def exchange(self, tx):
            raise AssertionError('no I/O expected')
    for addr, data, area in [(0x4000, b'', 0), (0x4000, bytes(65), 0), (0x84F3, b'12', 0),
                             (0x8000, b'\x00\x00', 0), (0x8C00, b'\x00', 0), (0x7E7F, b'12', 0),
                             (0x0080, b'\x00', 0),
                             (0x8000, b'1', 5), (0, b'1', 1), (0xFFFF, b'12', 6)]:
        with pytest.raises(ValueError):
            NoIO().write_device_area(addr, data, area)


def test_restore_aborts_without_write_when_values_move_after_planning(tmp_path):
    backup, _ = retain.load_dir(_dump_dir(tmp_path, 'b', Memory(synthetic_header())))
    cpu = _changed_cpu()
    original = cpu.set_running

    def stop_and_program_moves(run):
        original(run)
        if not run:
            struct.pack_into('<H', cpu.extended[6], 2 * 300, 100)   # program changed R300 before STOP
    cpu.set_running = stop_and_program_moves
    report = retain.restore(cpu, backup, tmp_path / 'r', execute=True)
    assert not report['ok'] and report['recovery'] == 'not needed: nothing was written'
    assert report['final_cpu_mode'] == 'RUN' and not any(e[0] == 'W' for e in cpu.log)


def test_legacy_counter_write_window_refused_before_io():
    class NoIO(Session):
        def __init__(self):
            self.lock = threading.RLock()

        def exchange(self, tx):
            raise AssertionError('no I/O expected')
    for addr, data in [(0x0BFC, bytes(4)), (0x0CDC, bytes(8)), (0x0C02, bytes(4)), (0x0C00, bytes(3)),
                       (0x1000, bytes(4)), (0x0C00, bytes(68))]:
        with pytest.raises(ValueError):
            NoIO().write_legacy_counter32(addr, data)


def test_bench_sample_header_battery_less_title_and_ranges():
    """Bytes of the 2026-11-23 GX sample (title, M600-700, D0-511, Battery Less Drive)."""
    header = bytearray(synthetic_header({**DEFAULT_LATCH, 'M': {'start': 600, 'end': 700},
                                         'D': {'start': 0, 'end': 511}}))
    header[0x10:0x30] = b'SAMPLE-2 TEST'.ljust(32)
    struct.pack_into('<H', header, 0x50, 0x4000)
    info = params.decode_parameters(bytes(header))
    assert info['title'] == 'SAMPLE-2 TEST' and info['plc_system_1']['battery_less_drive']
    assert info['latch']['M'] == {'start': 600, 'end': 700} and info['latch']['D'] == {'start': 0, 'end': 511}
    assert any('Battery Less Drive' in w for w in info['warnings'])
    assert retain.ranges(info)['battery_less_drive'] is True



def test_restore_reports_value_changed_before_stop(tmp_path):
    """The program changes D300 between planning and STOP: residual difference, ok False."""
    backup = retain.load_dir(_dump_dir(tmp_path, 'b', Memory(synthetic_header())))[0]
    cpu = _changed_cpu()
    original = cpu.set_running
    def stop_after_scan(run):
        if not run:
            struct.pack_into('<H', cpu.extended[0], 0x4000 + 2 * 300, 5)
        original(run)
    cpu.set_running = stop_after_scan
    report = retain.restore(cpu, backup, tmp_path / 'r', execute=True)
    assert report['executed'] and not report['ok'] and report['residual_differences'] == 1


def test_restore_keeps_verified_writes_when_run_fails(tmp_path):
    backup = retain.load_dir(_dump_dir(tmp_path, 'b', Memory(synthetic_header())))[0]
    cpu = _changed_cpu()
    original = cpu.set_running
    def run_fails(run):
        original(run)
        if run:
            raise ValueError('CPU state transition not confirmed')
    cpu.set_running = run_fails
    report = retain.restore(cpu, backup, tmp_path / 'r', execute=True)
    assert 'not needed' in report['recovery'] and report['written_frames'] == 2
    assert struct.unpack_from('<H', cpu.extended[0], 0x4000 + 2 * 210)[0] == 0xBEEF


def _with_blocks(capacity, params_, files, comments, offsets):
    header = bytearray(synthetic_header(steps=capacity))
    struct.pack_into('<6H', header, 0x44, offsets[0], params_, offsets[1], files,
                     offsets[2], comments)
    return params.decode_parameters(bytes(header))


def test_memory_areas_consistent_offsets():
    # 8k steps = 16 blocks; 8 parameter + 2 file register + 1 comment -> 5 program blocks.
    info = _with_blocks(8, 8, 2, 1, (5000 + 0x60, 13000 + 0x60, 15000 + 0x60))
    areas = info['memory_areas']
    assert (areas['parameter_blocks'], areas['file_register_blocks'],
            areas['comment_blocks'], areas['program_blocks']) == (8, 2, 1, 5)
    assert areas['offsets_consistent'] and areas['parameter_blocks_known']
    assert any('parameter blocks follow the header' in w for w in info['warnings'])
    # 64k steps: offsets in blocks.
    assert _with_blocks(64, 0, 4, 0, (0, 124, 0))['memory_areas']['offsets_consistent']


def test_memory_areas_inconsistent_and_unknown_count():
    info = _with_blocks(8, 3, 0, 0, (13000 + 0x60, 0, 0))
    assert info['memory_areas']['offsets_consistent']
    assert not info['memory_areas']['parameter_blocks_known']
    info = _with_blocks(8, 0, 2, 0, (0, 1234, 0))
    assert not info['memory_areas']['offsets_consistent']
    assert any('do not match' in w for w in info['warnings'])


def test_strict_verification_precedes_run(tmp_path):
    cpu = _changed_cpu()
    backup = retain.dump(Memory(synthetic_header()))[0]
    change_mode = cpu.set_running
    def transition(run):
        change_mode(run)
        if not run:
            cpu.extended[6][100] ^= 1
    cpu.set_running = transition
    result = retain.restore(cpu, backup, tmp_path / 'strict', execute=True)
    assert not result['ok'] and not cpu.running()
    assert result['verification_mode'] == 'strict'


def test_fast_restore_reports_order(tmp_path):
    cpu = _changed_cpu()
    result = retain.restore(cpu, retain.dump(Memory(synthetic_header()))[0],
                            tmp_path / 'fast', execute=True, verification='fast')
    assert result['ok'] and result['verification'] == 'not fully verified before RUN'


def test_bad_reply_blocks_io_until_resynchronized():
    port = HandshakePort([b'!', b'\x06'])
    session = Session(port)
    with pytest.raises(ValueError):
        session.set_running(False)
    with pytest.raises(ValueError, match='synchronization'):
        session.write_clock_registers(bytes(14))
    assert len(port.written) == 1
    port.reset_input_buffer = lambda: None
    port.replies = [b'\x06', *[bytes([v]) for v in frame('F75E')[:-2]], frame('F75E')[-2:], b'\x06']
    session.resynchronize()
    session.write_clock_registers(bytes(14))
    assert len(port.written) == 4


def test_restore_compares_all_keys(tmp_path):
    backup = retain.dump(Memory(synthetic_header()))[0]
    backup['values']['extra'] = 0
    result = retain.restore(_changed_cpu(), backup, tmp_path / 'r', execute=True)
    assert not result['ok'] and result['comparison']['only_before'] == ['extra']


@pytest.mark.parametrize('name,value', [('M500', 2), ('S500', -1), ('D210', True),
                                         ('R0', 65536), ('C255', 2**32), ('T246', 1.5)])
def test_restore_refuses_invalid_value_before_stop(tmp_path, name, value):
    backup = retain.dump(Memory(synthetic_header()))[0]
    backup['values'][name] = value
    cpu = _changed_cpu()
    with pytest.raises(ValueError):
        retain.restore(cpu, backup, tmp_path / 'r', execute=True)
    assert not cpu.log


def test_load_dir_checks_binary_values(tmp_path):
    directory = _dump_dir(tmp_path, 'b', Memory(synthetic_header()))
    path = directory / 'D.bin'
    data = bytearray(path.read_bytes())
    data[0] ^= 1
    path.write_bytes(data)
    with pytest.raises(ValueError):
        retain.load_dir(directory)


@pytest.mark.parametrize('kind', ['T_retentive', 'C16'])
def test_unqualified_family_requires_override(tmp_path, kind):
    cpu = _changed_cpu()
    backup, _, _ = retain.dump(cpu)
    span = next(s for s in backup['spans'] if s['kind'] == kind)
    cpu.extended[0][span['address']] ^= 1
    with pytest.raises(ValueError, match='not hardware-qualified'):
        retain.restore(cpu, backup, tmp_path / 'blocked', execute=True)
    assert not cpu.log
    assert retain.restore(cpu, backup, tmp_path / 'allowed', execute=True, allow_unqualified=True)['ok']


def test_failed_decode_masks_header(monkeypatch, tmp_path, capsys):
    import sys
    from fx3u import cli
    header = bytearray(synthetic_header())
    header[:2] = bytes(2)
    header[8:16] = b'abcdefgh'
    monkeypatch.setattr(Session, 'open', lambda *args: Memory(header))
    monkeypatch.setattr(sys, 'argv', ['fx3u', 'params', '--port', 'fake', '--wire-log', str(tmp_path / 'log')])
    with pytest.raises(SystemExit):
        cli.main()
    out = json.loads(capsys.readouterr().out)
    assert not out['decoded'] and out['header_hex'][16:32] == '*' * 16


@pytest.mark.parametrize('address', [0x0A00, 0x1000])
def test_raw_family_write_requires_override(address):
    port = HandshakePort([b'\x06'])
    session = Session(port)
    with pytest.raises(ValueError, match='not hardware-qualified'):
        session.write_device_area(address, bytes(2), 0)
    assert not port.written
    session.write_device_area(address, bytes(2), 0, allow_unqualified=True)
    assert len(port.written) == 1


def test_failed_control_read_keeps_session_blocked():
    port = HandshakePort([b'!', b'\x06', b'\x06'])
    port.reset_input_buffer = lambda: None
    session = Session(port)
    with pytest.raises(ValueError):
        session.running()
    with pytest.raises(ValueError):
        session.resynchronize()
    with pytest.raises(ValueError, match='synchronization'):
        session.running()
    assert len(port.written) == 3


def test_timeout_blocks_delayed_ack(monkeypatch):
    import itertools
    monkeypatch.setattr('fx3u.client.time.monotonic', itertools.count().__next__)
    port = HandshakePort([])
    session = Session(port)
    with pytest.raises(TimeoutError):
        session.write_clock_registers(bytes(14))
    port.replies.append(b'\x06')
    with pytest.raises(ValueError, match='synchronization'):
        session.write_clock_registers(bytes(14))
    assert len(port.written) == 1 and port.replies == [b'\x06']
