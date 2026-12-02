"""Single-owner programming-port session, proven Windows COM/FX3U profile."""
import ctypes
import hashlib
import json
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .bytecode import REGION_SIZE, disassemble

BASE, BLOCK = 0x1805C, 254


def image_readback_lower_bound(size, baudrate=9600):
    """Wire minimum for response data only; never a STOP-duration estimate.

    Transport is 9600 or 115200 baud, 7E1: start + 7 data + parity + stop
    equals ten bits for each of the two ASCII HEX characters per image byte.
    Requests, framing, writes, adapter delays and recovery are excluded.
    """
    return {'image_bytes': size, 'ascii_hex_characters': size * 2,
            'baudrate': baudrate, 'serial_format': '7E1', 'bits_per_character': 10,
            'response_data_min_seconds': size * 2 * 10 / baudrate,
            'scope': 'response data only; excludes framing, requests, writes and delays',
            'hardware_stop_timing_qualified': False}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def frame(payload):
    body = payload.encode('ascii') + b'\x03'
    return b'\x02'+body+f'{sum(body)&255:02X}'.encode()


def payload(rx):
    if len(rx) < 5 or rx[:1] != b'\x02' or rx[-3:-2] != b'\x03':
        raise ValueError('Expected framed response')
    if rx[-2:] != f'{sum(rx[1:-2])&255:02X}'.encode():
        raise ValueError('Checksum mismatch')
    return rx[1:-3]


def data_bytes(rx, count):
    body = payload(rx)
    if len(body) != count*2:
        raise ValueError('Wrong response byte count')
    result = bytes.fromhex(body.decode('ascii'))
    if len(result) != count:
        raise ValueError('Invalid hex data')
    return result


# Error registers D8060-D8069 (FX programming manual, "Error detection devices").
# Codes are grouped by their first two digits; meanings of single codes: error code
# tables of the FX3U programming manual.
ERROR_REGISTERS = {
    'D8060': 'I/O configuration error: first I/O number of the missing unit',
    'D8061': 'PLC hardware error code (61xx)',
    'D8062': 'Programming-port communication error code (62xx)',
    'D8063': 'Serial communication / parallel link error code, ch1 (63xx)',
    'D8064': 'Parameter error code (64xx)',
    'D8065': 'Syntax error code (65xx)',
    'D8066': 'Program (circuit) error code (66xx)',
    'D8067': 'Operation error code (67xx)',
    'D8068': 'Step number of the latched operation error',
    'D8069': 'Step number of the M8065-M8067 error',
}
CODE_GROUPS = {61: 'hardware', 62: 'programming port', 63: 'serial communication',
               64: 'parameter', 65: 'syntax', 66: 'program circuit', 67: 'operation'}
CODE_REGISTERS = ('D8061', 'D8062', 'D8063', 'D8064', 'D8065', 'D8066', 'D8067')


def _io_number(value):
    """D8060 holds e.g. 1020 for X20: first digit 1 = X, 0 = Y, then the octal number."""
    text = f'{value:04d}'
    return {'1': 'X', '0': 'Y'}.get(text[0], '?') + text[1:].lstrip('0').rjust(1, '0')


def describe_errors(registers):
    """Readable view of the non-zero error registers in ``registers`` (D8060-D8069)."""
    out = {}
    for name, meaning in ERROR_REGISTERS.items():
        value = registers.get(name, 0)
        if not value:
            continue
        item = {'value': value, 'meaning': meaning}
        if name in CODE_REGISTERS:
            item['group'] = CODE_GROUPS.get(value // 100, 'unknown')
        elif name == 'D8060':
            item['device'] = _io_number(value)
        out[name] = item
    return out


class NakError(ValueError):
    """The CPU answered NAK (0x15). Other unexpected bytes raise plain ValueError."""


# 115200: the frames GX sends before the switch (passive traces 2026-11-07 and 2026-11-23, and the
# fx3u-node firmware that replays them since 2026-12): read 4 B at 0x0EE8 (a value of this CPU), write
# the matching 4 B to 0x0EEC, then "A5". The 0x0EEC value is a function of the 0x0EE8 value, found in
# GX (EasySocket, decompiled function that writes 0x0EEC): x = 0x0EE8 as little-endian u32,
# u = rotl(x, 18) + x, key = rotl(u, 2) ^ x. It reproduces all three pairs seen from GX (BAUD_PAIRS).
BAUD_HIGH = 115200
BAUD_PAIRS = {bytes.fromhex('e5338a94'): bytes.fromhex('d02b0804'),
              bytes.fromhex('9b57ee71'): bytes.fromhex('c82a9e30'),
              bytes.fromhex('3070bfa2'): bytes.fromhex('859cb82c')}  # 3rd CPU, GX session 2026-12-02


def baud_key(guard):
    """0x0EEC value for a 0x0EE8 value (4 bytes each), as GX computes it."""
    rotl = lambda v, n: ((v << n) | (v >> (32 - n))) & 0xFFFFFFFF  # noqa: E731
    x = int.from_bytes(bytes(guard), 'little')
    u = (rotl(x, 18) + x) & 0xFFFFFFFF
    return (rotl(u, 2) ^ x).to_bytes(4, 'little')


BAUD_SETTLE_S = .12  # GX: ~130 ms between the A5 ACK and the ENQ at 115200
# A shared line (a node that polls the CPU and yields on a foreign byte): the first ENQ may meet the
# end of a reply to the other master. GX also repeats its first ENQ.
PROBE_ATTEMPTS, PROBE_GAP_S = 4, .3


def _apply_dcb(port):
    """Hardware handshake profile of the qualified SC-09 adapter (again after each speed change)."""
    from serial import win32
    dcb = win32.DCB()
    dcb.DCBlength = ctypes.sizeof(dcb)
    if not win32.GetCommState(port._port_handle, ctypes.byref(dcb)):
        raise OSError('GetCommState failed')
    dcb.fOutxCtsFlow, dcb.fDtrControl, dcb.fRtsControl = 1, 0, 1
    if not win32.SetCommState(port._port_handle, ctypes.byref(dcb)):
        raise OSError('SetCommState failed')


QUALIFIED_CPU = 24311  # D8001 of the qualified FX3U (firmware 3.11)


class Session:
    """One lock per serial handle. Do not share an adapter with another process."""
    sync_uncertain = False
    cpu_version = QUALIFIED_CPU  # D8001 the caller accepted (another value: explicit, unqualified)
    baudrate = 9600
    network = False
    baud_note = None

    def __init__(self, port, log=None):
        self.port, self.log = port, log
        self.lock = threading.RLock()

    @classmethod
    def open(cls, name, log=None, baud=9600, cpu_version=QUALIFIED_CPU):
        """baud: 9600 (qualified default), 115200 (fail if not reached) or 'auto' (115200 when the
        CPU is already there or switches like with GX, else 9600; see ``baud_note``)."""
        if baud not in (9600, BAUD_HIGH, 'auto'):
            raise ValueError('baud must be 9600, 115200 or auto')
        import serial
        network = str(name).startswith('socket://')
        if network:
            # fx3u-node network deploy: the node relays raw bytes at its own UART speed (it already
            # switched the CPU); the host does not change speed, so no GX switch sequence here.
            port = serial.serial_for_url(name, timeout=.2, write_timeout=2)
        else:
            if sys.platform != 'win32':
                raise RuntimeError('Live transport is qualified only with native Windows Python')
            port = serial.Serial(name, baudrate=9600, bytesize=7, parity='E', stopbits=1,
                                 timeout=.2, write_timeout=2)
        try:
            if not network:
                _apply_dcb(port)
            port.reset_input_buffer()  # Purge AFTER DCB, not before.
            session = cls(port, log)
            session.network = network
            session.cpu_version = cpu_version
            if network:
                if not session._probe(BAUD_HIGH):
                    session.handshake()
                session.baud_note = 'network relay (node UART speed)'
            elif baud != 9600 and session._probe(BAUD_HIGH):
                session.baud_note = 'cpu already at 115200'
            elif not session._probe(9600):
                session.handshake()  # the qualified 9600 path decides (NAK retries, errors)
            if not session._cpu_ok():
                raise ValueError(f'CPU version D8001={session._d8001()} differs from the accepted {cpu_version} '
                                 f'(qualified: {QUALIFIED_CPU}; another value needs --cpu-version)')
            if baud != 9600 and session.baudrate != BAUD_HIGH and not network:
                session.baud_note = session._switch_high()
                if baud == BAUD_HIGH and session.baudrate != BAUD_HIGH:
                    raise ValueError(f'115200 not reached: {session.baud_note}')
            return session
        except BaseException:
            port.close()
            raise

    def _d8001(self):
        return int.from_bytes(self.read(0x0E02, 2), 'little')

    def _cpu_ok(self):
        return self._d8001() == self.cpu_version

    def _set_speed(self, baud):
        if getattr(self, 'network', False):
            pass  # the node owns the UART speed
        elif self.port.baudrate != baud:
            self.port.baudrate = baud
            _apply_dcb(self.port)  # pyserial rebuilds the DCB on a speed change
        self.baudrate = baud
        self.port.reset_input_buffer()

    def _probe(self, baud, attempts=PROBE_ATTEMPTS):
        """Up to ``attempts`` ENQ at ``baud``; True on the first ACK (NAK or foreign bytes: wait, again)."""
        self._set_speed(baud)
        for attempt in range(attempts):
            try:
                self.ack(b'\x05')
                return True
            except (ValueError, TimeoutError):
                self.sync_uncertain = False
                if attempt + 1 < attempts:
                    time.sleep(PROBE_GAP_S)
                self.port.reset_input_buffer()
        return False

    def _switch_high(self):
        """GX sequence at 9600: read 0x0EE8, write the known pair to 0x0EEC, A5, then ENQ at 115200.
        Returns a note; on failure the session is back at a confirmed 9600."""
        guard = bytes(data_bytes(self.exchange(frame('E000EE804')), 4))
        key = baud_key(guard)
        self.ack(frame('E100EEC04' + key.hex().upper()))
        self.ack(frame('A5'))
        time.sleep(BAUD_SETTLE_S)
        if self._probe(BAUD_HIGH) and self._cpu_ok():
            return 'switched to 115200 (GX sequence)'
        self._set_speed(9600)
        time.sleep(BAUD_SETTLE_S)
        self.handshake()
        return 'switch to 115200 failed, back at 9600'

    def close(self):
        self.port.close()

    def handshake(self, retry_delay=.5, attempts=3):
        """ENQ/ACK, repeated only after NAK (at most ``attempts`` ENQ). The qualified CPU
        answered ENQ with NAK for up to ~0.3 s after a GX Works2 monitoring session."""
        for attempt in range(attempts):
            try:
                return self.ack(b'\x05')
            except NakError:
                if attempt == attempts - 1:
                    raise
                time.sleep(retry_delay)

    def resynchronize(self):
        """Discard pending input, then confirm the link and the qualified CPU profile."""
        with self.lock:
            self.sync_uncertain = True
            self.port.reset_input_buffer()
            self.sync_uncertain = False
            try:
                self.handshake()
                if not self._cpu_ok():
                    raise ValueError('Control read differs from qualified CPU profile')
            except BaseException:
                self.sync_uncertain = True
                raise

    def exchange(self, tx):
        """Send ``tx`` and return the reply; raise NakError for NAK (0x15) only."""
        with self.lock:
            if self.sync_uncertain:
                raise ValueError('Uncertain synchronization; resynchronize before further I/O')
            rx, error = bytearray(), None
            start = time.time_ns()
            deadline = time.monotonic()+3
            def exact(n):
                out = bytearray()
                while len(out) < n and time.monotonic() < deadline:
                    out.extend(self.port.read(n-len(out)))
                if len(out) != n:
                    raise TimeoutError('Incomplete response')
                return out
            try:
                self.port.dtr = True
                self.port.rts = True
                if self.port.write(tx) != len(tx):
                    raise OSError('Short write')
                rx.extend(exact(1))
                if rx == b'\x02':
                    while rx[-1] != 3 and len(rx) < 2048:
                        rx.extend(exact(1))
                    if rx[-1] != 3:
                        raise ValueError('Oversized response')
                    rx.extend(exact(2))
                    payload(rx)
                elif rx == b'\x15':
                    raise NakError('NAK/unexpected reply: 15')
                elif rx != b'\x06':
                    raise ValueError(f'NAK/unexpected reply: {rx.hex()}')
                command = tx[1:-3]
                if command.startswith((b'0', b'E0')):
                    data_bytes(rx, int(command[-2:], 16))
                elif command.startswith(b'F501'):
                    if payload(rx) not in (b'0', b'1'):
                        raise ValueError('Unknown bit state')
                elif command == b'F8':
                    body = payload(rx)
                    if len(body) != 5 or any(c not in b'0123456789abcdefABCDEF' for c in body):
                        raise ValueError('Invalid END address reply')
                elif tx == b'\x05' or command.startswith((b'1', b'7', b'8', b'E1', b'E7', b'E8', b'FC')):
                    if rx != b'\x06':
                        raise ValueError('Expected ACK')
                return bytes(rx)
            except BaseException as exc:
                self.sync_uncertain = not isinstance(exc, NakError)
                error = str(exc)
                raise
            finally:
                self.port.dtr = False
                self.port.rts = False
                if self.log:
                    self.log.write(json.dumps({'at_ns': start, 'finished_ns': time.time_ns(),
                                               'tx': tx.hex(), 'rx': (None if tx == frame('E0180005C') else rx.hex()), 'error': error})+'\n')
                    self.log.flush()

    def ack(self, tx):
        if self.exchange(tx) != b'\x06':
            raise ValueError('Expected ACK')

    def read(self, addr, count):
        if not 1 <= count <= BLOCK or not 0 <= addr <= 0xFFFF:
            raise ValueError('Legacy read range')
        return data_bytes(self.exchange(frame(f'0{addr:04X}{count:02X}')), count)

    @property
    def region_size(self):
        return getattr(self, '_program_size', REGION_SIZE)

    # Read-only E0<area> windows the bench CPU answered with data (2026-11-23 probe).
    # Area 0: bits/words from 0x0000 (legacy-sized M/S, D at 0x4000, D8000 at 0x8000) and
    # 0x8800 (full M and S images). Area 6: file registers R0-R32767 at 2n.
    DEVICE_AREAS = {0: ((0x0000, 0x84F4), (0x8800, 0x99CA)), 6: ((0x0000, 0x10000),)}

    def read_device_area(self, addr, count, area=0):
        """Read-only extended device read (E0<area>); refuses addresses outside DEVICE_AREAS."""
        windows = self.DEVICE_AREAS.get(area, ())
        if not 1 <= count <= BLOCK or not any(lo <= addr and addr + count <= hi for lo, hi in windows):
            raise ValueError('Outside the observed extended device area')
        return data_bytes(self.exchange(frame(f'E0{area}{addr:04X}{count:02X}')), count)

    # Bench evidence by device family: docs/evidence.md#write_20261123.
    QUALIFIED_WRITE_FAMILIES = frozenset(('M', 'S', 'D', 'R', 'C32'))
    WRITE_WINDOWS = {0: {'C16': (0x0A00, 0x0B90), 'T': (0x1000, 0x1400),
                         'D': (0x4000, 0x7E80), 'M': (0x8800, 0x8BC0), 'S': (0x8CE0, 0x8EE0)},
                     6: {'R': (0, 0x10000)}}
    WRITE_UNIT = 64

    def write_device_area(self, addr, data, area, *, allow_unqualified=False):
        windows = self.WRITE_WINDOWS.get(area, {})
        family = next((name for name, (lo, hi) in windows.items()
                       if lo <= addr and addr + len(data) <= hi), None)
        if not 1 <= len(data) <= self.WRITE_UNIT or family is None:
            raise ValueError('Outside the extended write area')
        if family not in self.QUALIFIED_WRITE_FAMILIES and not allow_unqualified:
            raise ValueError(f'{family} writes are not hardware-qualified')
        self.ack(frame(f'E1{area}{addr:04X}{len(data):02X}{bytes(data).hex().upper()}'))

    # Legacy write window for 32-bit counter values C200-C255 only (qualified with C230).
    LEGACY_WRITE_WINDOW = (0x0C00, 0x0CE0)

    def write_legacy_counter32(self, addr, data):
        """Legacy device write ('1' frame) restricted to the C200-C255 value image."""
        lo, hi = self.LEGACY_WRITE_WINDOW
        if not 1 <= len(data) <= self.WRITE_UNIT or len(data) % 4 or addr % 4 \
                or not lo <= addr or addr + len(data) > hi:
            raise ValueError('Outside the qualified legacy counter write window')
        self.ack(frame(f'1{addr:04X}{len(data):02X}{bytes(data).hex().upper()}'))

    # Real-time clock (bench GX trace 2026-11-23, docs/rtc.md). Special-device writes are
    # limited to exactly these two operations: FORCE of M8015 and the D8013-D8019 block.
    CLOCK_ADDRESS, CLOCK_BYTES, CLOCK_HOLD = 0x801A, 14, 8015

    def force_special(self, number, on):
        """FORCE ON/OFF of a special M bit (E7/E8, address 0x6000 + n - 8000, little endian).

        Only M8015 (clock stop and preset) is allowed; STOP/RUN (M8037) use set_running.
        """
        if number != self.CLOCK_HOLD:
            raise ValueError('Only M8015 may be forced')
        address = (0x6000 + number - 8000).to_bytes(2, 'little').hex().upper()
        self.ack(frame(('E7' if on else 'E8') + address))

    def write_clock_registers(self, data):
        """Write D8013-D8019 (seconds..day of week) in one E10 frame; nothing else."""
        if len(data) != self.CLOCK_BYTES:
            raise ValueError('Clock write needs exactly D8013-D8019')
        self.ack(frame(f'E10{self.CLOCK_ADDRESS:04X}{len(data):02X}{bytes(data).hex().upper()}'))

    def read_header(self):
        """Read-only: the 92-byte program/parameter header at 0x18000."""
        return data_bytes(self.exchange(frame('E0180005C')), 92)

    def qualify_full_region(self):
        from .layout import qualify_program_header
        with self.lock:
            header = self.read_header()
            layout = qualify_program_header(header)
            if layout.base != BASE:
                raise ValueError('Qualified program base differs from this transport profile')
            self._program_size = layout.capacity
            self._program_header = header
            return layout

    def read_block(self, offset):
        if offset not in range(0, self.region_size, BLOCK):
            raise ValueError('Outside qualified program region')
        count = min(BLOCK, self.region_size-offset)
        return data_bytes(self.exchange(frame(f'E0{BASE+offset:05X}{count:02X}')), count)

    def image(self):
        with self.lock:
            return b''.join(self.read_block(i) for i in range(0, self.region_size, BLOCK))

    def write_block(self, offset, data):
        if offset not in range(0, self.region_size, BLOCK) or len(data) != min(BLOCK, self.region_size-offset):
            raise ValueError('Outside qualified program region')
        self.ack(frame(f'E1{BASE+offset:05X}{len(data):02X}{data.hex().upper()}'))

    # Online program change, as GX Works2 does it (passive trace 2026-11-23, docs/online-change.md):
    # F8 reads the END address, FC replaces a block (old length -> new length) and the CPU moves
    # the rest of the program; M8105 is ON while the CPU applies it.
    EDIT_UNIT = 64
    STATUS_BITS = {8000: 0x000, 8018: 0x012, 8019: 0x013, 8105: 0x069}

    def read_program(self, offset, count):
        if offset % 2 or not 1 <= count <= BLOCK or offset < 0 or offset + count > self.region_size:
            raise ValueError('Outside qualified program region')
        return data_bytes(self.exchange(frame(f'E0{BASE+offset:05X}{count:02X}')), count)

    def program_end(self):
        """Byte offset of END in the running program (F8 answers its address)."""
        address = int(payload(self.exchange(frame('F8'))).decode('ascii'), 16)
        if not BASE <= address < BASE + self.region_size or (address - BASE) % 2:
            raise ValueError('END address outside the program region')
        return address - BASE

    def replace_program(self, offset, old_length, data):
        """FC: replace old_length bytes at offset with data (length may differ)."""
        if offset % 2 or old_length % 2 or len(data) % 2 or offset < 0 \
                or not 2 <= old_length <= self.EDIT_UNIT or not 2 <= len(data) <= self.EDIT_UNIT \
                or offset + max(old_length, len(data)) > self.region_size:
            raise ValueError('Outside qualified online edit range')
        self.ack(frame(f'FC{BASE+offset:05X}{old_length:04X}{len(data):04X}{bytes(data).hex().upper()}'))

    def status_bit(self, number):
        """F501 status read of one special M bit (observed: M8000, M8018, M8019, M8105)."""
        if number not in self.STATUS_BITS:
            raise ValueError('Special bit not observed')
        state = payload(self.exchange(frame(f'F501{self.STATUS_BITS[number]:03X}60')))
        if state not in (b'0', b'1'):
            raise ValueError('Unknown bit state')
        return state == b'1'

    def running(self):
        state = payload(self.exchange(frame('F50100060')))
        if state not in (b'0', b'1'):
            raise ValueError('Unknown CPU state')
        return state == b'1'

    def set_running(self, run):
        self.ack(frame('E82560' if run else 'E72560'))
        deadline = time.monotonic()+2
        while self.running() != run:
            if time.monotonic() >= deadline:
                diagnostics = self.read(0x0E78, 20).hex()
                raise ValueError(f'CPU state transition not confirmed; D8060..69 raw={diagnostics}')
            time.sleep(.05)

    def d(self, number):
        if not 0 <= number <= 127:
            raise ValueError('Outside qualified D range')
        return int.from_bytes(self.read(0x1000+2*number, 2), 'little')

    def diagnostics(self):
        """Special D word map from the FX programming-port memory layout.

        Meanings: Mitsubishi diagnostic devices manual (not protocol opcodes).
        D8004 is a relay number, not the error code itself.
        """
        with self.lock:
            registers = {}
            for first, count in [(8000, 18), (8060, 10)]:
                raw = self.read(0x0E00+2*(first-8000), count*2)
                registers.update({f'D{first+i}': int.from_bytes(raw[2*i:2*i+2], 'little')
                                  for i in range(count)})
            return {'special_registers_unsigned': registers,
                    'lowest_error_relay': registers['D8004'] or None,
                    'scan_ms': {key: registers[dev]/10 for key, dev in
                                [('current', 'D8010'), ('minimum', 'D8011'), ('maximum', 'D8012')]},
                    'errors': describe_errors(registers),
                    'run': self.running()}

    def snapshot(self):
        with self.lock:
            started = datetime.now(timezone.utc).isoformat()
            bits = {}
            for typ, addr, count in [('X', 0x80, 24), ('Y', 0xA0, 24),
                                     ('M', 0x100, 256), ('T', 0xC0, 49)]:
                raw = self.read(addr, (count+7)//8)
                for i in range(count):
                    name = typ+(f'{i:03o}' if typ in 'XY' else str(i))
                    bits[name] = bool(raw[i//8] & (1 << (i%8)))
            registers = {}
            for first, count in [(0, 24), (100, 28)]:
                raw = self.read(0x1000+2*first, count*2)
                registers.update({f'D{first+i}': int.from_bytes(raw[2*i:2*i+2], 'little')
                                  for i in range(count)})
            running = self.running()
            timer_values = self.read(0x800, 98).hex()
            counter = int.from_bytes(self.read(0xA00, 2), 'little')
            return {'started_utc': started, 'finished_utc': datetime.now(timezone.utc).isoformat(),
                    'atomic': False, 'run': running, 'bits': bits, 'registers': registers,
                    'timer_values_raw_hex': timer_values,
                    'counter_values_unsigned': {'C0': counter}}

    def deploy(self, candidate, expected_sha, out_dir, *, decoder=None, leave_stopped=False):
        """RAM only, same fixed region. Compare the full image in STOP before RUN.

        No automatic retry of an uncertain program write. On failure restore the
        fresh preflight image and compare its bytes before RUN. Failed recovery
        attempts STOP once more, then independently reports STOP/RUN/unknown;
        a broken connection cannot guarantee the final CPU mode.

        leave_stopped also issues and verifies STOP when the image is unchanged,
        and suppresses RUN during recovery. The CPU-maintained full-region sum
        remains deferred until RUN. Verified STOP does not establish machine safety.

        Timings cover host-observed STOP requests through confirmed RUN, including
        uncertain CPU time. Phase intervals can belong to one continuous stop;
        unresumed_stop_elapsed_seconds is an open observation, not total downtime.
        """
        decoder = disassemble if decoder is None else decoder
        if len(candidate) != self.region_size:
            raise ValueError('Wrong region size')
        decoder(candidate)
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=False)
        with self.lock:
            if self.region_size != REGION_SIZE:
                self.qualify_full_region()
                (out_dir/'program-header.bin').write_bytes(self._program_header)
            before = self.image()
            (out_dir/'before.bin').write_bytes(before)
            if digest(before) != expected_sha:
                raise ValueError('Preflight differs from expected image; no write performed')
            decoder(before)
            if self.region_size != REGION_SIZE:
                from .layout import validate_program_checksum
                validate_program_checksum(self._program_header, before)
            if not self.running():
                raise ValueError('CPU must initially be RUN')
            dirty = [i for i in range(0, self.region_size, BLOCK)
                     if before[i:i+BLOCK] != candidate[i:i+BLOCK]]
            report = {'ok': False, 'before_sha256': digest(before),
                      'candidate_sha256': digest(candidate), 'dirty_offsets': dirty,
                      'ram_only': True, 'leave_stopped': leave_stopped,
                      'pre_run_image_verified': False,
                      'verification_policy': 'full_image_in_stop',
                      'full_image_readback': image_readback_lower_bound(self.region_size, self.baudrate),
                      'stop_intervals': [], 'stop_request_to_run_seconds': [],
                      'stop_timing_scope': 'host-observed STOP request to confirmed RUN; '
                      'phase intervals may share one continuous STOP; uncertain CPU time is included'}
            if self.region_size != REGION_SIZE:
                report['checksum_status'] = 'not_verified'
            touched = False
            interval = None
            unresumed_stop_started = None

            def start_interval(phase):
                nonlocal interval, unresumed_stop_started
                interval = {'phase': phase, 'started': time.monotonic(),
                            'stop_confirmed': False}
                if unresumed_stop_started is None:
                    unresumed_stop_started = interval['started']

            def finish_interval(end):
                nonlocal interval, unresumed_stop_started
                finished = time.monotonic()
                seconds = finished - interval.pop('started')
                run_confirmed = end in ('run_confirmed', 'final_status_run')
                report['stop_intervals'].append({**interval, 'seconds': seconds,
                                                'end': end,
                                                'run_confirmed': run_confirmed})
                if run_confirmed:
                    report['stop_request_to_run_seconds'].append(finished - unresumed_stop_started)
                    unresumed_stop_started = None
                interval = None
                return seconds

            try:
                if dirty or leave_stopped:
                    touched = True
                    start_interval('deploy')
                    self.set_running(False)
                    if self.running():
                        raise ValueError('STOP verification failed before program access')
                    interval['stop_confirmed'] = True
                    for i in dirty:
                        self.write_block(i, candidate[i:i+BLOCK])
                        if self.read_block(i) != candidate[i:i+BLOCK]:
                            raise ValueError('Block readback differs')
                    stopped_image = self.image()
                    (out_dir/'stopped.bin').write_bytes(stopped_image)
                    if stopped_image != candidate:
                        raise ValueError('Stopped image differs')
                    report['pre_run_image_verified'] = True
                    if not leave_stopped:
                        self.set_running(True)
                        report['stop_seconds'] = finish_interval('run_confirmed')
                if self.region_size != REGION_SIZE:
                    self.qualify_full_region()
                # There has been no write or RUN since the complete stopped read.
                # Avoid another full-region transfer while deliberately in STOP.
                after = stopped_image if leave_stopped else self.image()
                if self.region_size != REGION_SIZE:
                    if leave_stopped:
                        report['checksum_status'] = 'deferred_until_run'
                    else:
                        validate_program_checksum(self._program_header, after)
                        report['checksum_status'] = 'verified_after_run'
                    (out_dir/'after-program-header.bin').write_bytes(self._program_header)
                (out_dir/'after.bin').write_bytes(after)
                expected_run = not leave_stopped
                if after != candidate or self.running() != expected_run:
                    mode = 'STOP' if leave_stopped else 'RUN'
                    raise ValueError(f'Final image/{mode} verification failed')
                if leave_stopped:
                    report['stop_verification_seconds'] = finish_interval('stopped_at_return')
                report['ok'] = True
                report['final_cpu_mode'] = 'STOP' if leave_stopped else 'RUN'
            except BaseException as exc:
                report['error'] = str(exc)
                if interval is not None:
                    report['stop_attempt_seconds'] = finish_interval('failure')
                if touched:
                    try:
                        start_interval('recovery')
                        if self.sync_uncertain:
                            self.resynchronize()
                        self.set_running(False)
                        if self.running():
                            raise ValueError('Recovery STOP verification failed before program access')
                        interval['stop_confirmed'] = True
                        # Restore all possibly touched blocks, including uncertain writes.
                        for i in dirty:
                            self.write_block(i, before[i:i+BLOCK])
                        restored = self.image()
                        (out_dir/'recovery.bin').write_bytes(restored)
                        if restored != before:
                            raise ValueError('Recovery image differs')
                        if not leave_stopped:
                            self.set_running(True)
                            report['recovery_stop_seconds'] = finish_interval('run_confirmed')
                        if self.region_size != REGION_SIZE:
                            self.qualify_full_region()
                            if leave_stopped:
                                report['recovery_checksum_status'] = 'deferred_until_run'
                            else:
                                validate_program_checksum(self._program_header, restored)
                                report['recovery_checksum_status'] = 'verified_after_run'
                        if leave_stopped and self.running():
                            raise ValueError('Recovery STOP verification failed')
                        if leave_stopped:
                            report['recovery_stop_verification_seconds'] = finish_interval('stopped_at_return')
                        report['recovered'] = True
                    except BaseException as recovery:
                        report['recovery_error'] = str(recovery)
                        if interval is not None:
                            report['recovery_stop_attempt_seconds'] = finish_interval('failure')
                        report['recovery_stop_attempted'] = True
                        start_interval('final_stop')
                        try:
                            self.set_running(False)
                        except BaseException as stop:
                            report['recovery_stop_error'] = str(stop)
                # Do not infer a final mode from a command ACK or its failure.
                try:
                    report['final_cpu_mode'] = 'RUN' if self.running() else 'STOP'
                except BaseException as state:
                    report['final_cpu_mode'] = 'unknown'
                    report['final_cpu_mode_error'] = str(state)
                if interval is not None:
                    interval['stop_confirmed'] = report['final_cpu_mode'] == 'STOP'
                    finish_interval('final_status_' + report['final_cpu_mode'].lower())
                if leave_stopped and report['final_cpu_mode'] != 'STOP':
                    report.pop('recovered', None)
                raise
            finally:
                if unresumed_stop_started is not None:
                    # STOP deliberately continuing or CPU mode unknown: this is
                    # elapsed observation only, never a completed downtime.
                    report['unresumed_stop_elapsed_seconds'] = time.monotonic() - unresumed_stop_started
                (out_dir/'result.json').write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
            return report
