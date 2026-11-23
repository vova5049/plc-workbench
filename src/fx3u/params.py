"""Read-only decoder for the FX3U parameter header (92 bytes at 0x18000).

Evidence (see docs/parameters.md):
- ``sample``: one CPU 3.11 header compared with the GX Works2 FX Parameter dialog
  of the project read from that CPU.
- ``static``: field layout derived from the GX Works2 parameter converter
  (common <-> CPU format), both directions, without running it.
- ``hypothesis``: field position is known statically; its name or meaning is not
  confirmed by a sample with a non-default value.
Only conclusions are recorded here; no vendor code or tables are copied.
"""
import struct

HEADER_SIZE = 92
EVIDENCE = 'static_layout_single_sample'
CAPACITY_CODES = (2, 4, 8, 16, 32, 64)

# name, word offset of start (end follows), decode(raw)->number, encode(number)->raw,
# range that GX Works2 allows for the latch setting of this device.
LATCH_FIELDS = (
    ('M', 0x30, lambda v: v - 0x800, lambda n: n + 0x800, (0, 1023)),
    ('S', 0x34, lambda v: v, lambda n: n, (0, 999)),
    ('C16', 0x38, lambda v: v - 0xE00, lambda n: n + 0xE00, (0, 199)),
    ('C32', 0x3C, lambda v: v - 0xE00, lambda n: n + 0xE00, (200, 255)),
    ('D', 0x40, lambda v: v // 2 if v % 2 == 0 else -1, lambda n: 2 * n, (0, 511)),
)
PROTECTION = slice(0x08, 0x10)
TITLE = slice(0x10, 0x30)
UNMAPPED = ((0x06, 0x08), (0x56, HEADER_SIZE))
PARITY = {0: 'none', 1: 'odd', 3: 'even'}
BAUD = {3: 300, 4: 600, 5: 1200, 6: 2400, 7: 4800, 8: 9600, 9: 19200}


def _ascii(raw, name):
    try:
        return raw.decode('ascii')
    except UnicodeDecodeError:
        raise ValueError(f'{name} is not ASCII; unknown parameter encoding') from None


KEYWORD_CHARS = frozenset(b'0123456789ABCDEF')


def _protection(raw):
    """Keyword field. GX treats a keyword as set when all 8 bytes are 0-9/A-F; the value
    is stored in clear, so it is never reported, only its state."""
    if raw == b' ' * 8:
        state = 'blank'
    elif all(b in KEYWORD_CHARS for b in raw):
        state = 'keyword_set'
    else:
        state = 'other'
    return {'state': state, 'blank': state == 'blank', 'keyword_set': state == 'keyword_set',
            'hex': raw.hex() if state == 'other' else None,
            'evidence': 'static: keyword field; set = 8 characters 0-9/A-F'}


PARAMETER_BLOCK_COUNTS = (0, 1, 8, 9, 18, 19, 26, 27)


def _memory_areas(word):
    """Block counts (1 block = 1000 bytes = 500 steps) and the area offsets that the GX
    parameter converter computes from them. The offsets are checked, not trusted."""
    capacity, params, files, comments = word(0), word(0x46), word(0x4A), word(0x4E)
    program = capacity * 2 - params - files - comments
    expected = [0, 0, 0]
    if capacity < 64:  # byte offsets
        base = program * 1000 + 0x60
        steps = (0, params * 1000, (params + files) * 1000)
    else:  # 64k steps: offsets in blocks
        base, steps = program, (0, params, params + files)
    for i, count in enumerate((params, files, comments)):
        if count:
            expected[i] = (base + steps[i]) & 0xFFFF
    actual = [word(0x44), word(0x48), word(0x4C)]
    return {
        'parameter_blocks': params, 'file_register_blocks': files, 'comment_blocks': comments,
        'program_blocks': program, 'area_offsets': actual,
        'offsets_consistent': actual == expected and program >= 0,
        'parameter_blocks_known': params in PARAMETER_BLOCK_COUNTS,
        'evidence': 'static: 0x46 = parameter blocks after the header (GX reads 92 + 1000 x n '
                    'bytes), offsets from the converter; 0x4A file registers by the common-'
                    'format record, 0x4E comments by elimination (not confirmed by a sample)'}


def _ch1(word, station, timeout):
    if word == 0:
        return {'configured': False, 'raw': 0}
    return {'configured': True, 'raw': word,
            'data_bits': 8 if word & 1 else 7,
            'parity': PARITY.get(word >> 1 & 3, 'unknown'),
            'stop_bits': 2 if word & 8 else 1,
            'baud': BAUD.get(word >> 4 & 0xF, 'unknown'),
            'high_byte_flags_hex': f'{word >> 8:02x}',
            'header': bool(word & 0x100), 'terminator': bool(word & 0x200),
            'control_line_code': word >> 10 & 7, 'sum_check': bool(word & 0x2000),
            'protocol': 'dedicated' if word & 0x4000 else 'none',
            'transmission_control': 'format 4' if word & 0x8000 else 'format 1',
            'station_byte': station, 'timeout_byte': timeout,
            'evidence': 'static: the converter sets every bit at its D8120 position '
                        '(FX communication manual, D8120); station/timeout byte order hypothesis'}


def decode_parameters(header):
    """Return decoded fields; raise ValueError for any value outside the known encoding."""
    if len(header) != HEADER_SIZE:
        raise ValueError('Parameter header must be 92 bytes')
    word = lambda offset: struct.unpack_from('<H', header, offset)[0]
    if word(0) not in CAPACITY_CODES:
        raise ValueError(f'Memory capacity code {word(0)} is outside the known encoding')
    protection = header[PROTECTION]
    title = _ascii(header[TITLE], 'Title')
    latch = {}
    for name, offset, decode, _, (low, high) in LATCH_FIELDS:
        start, end = decode(word(offset)), decode(word(offset + 2))
        if not (low <= start <= high and low <= end <= high and start <= end):
            raise ValueError(f'{name} latch words 0x{word(offset):04X}/0x{word(offset+2):04X} '
                             'are outside the known encoding')
        latch[name] = {'start': start, 'end': end}
    system = word(0x50)
    info = {
        'memory_capacity_steps': word(0) * 1000,
        'checksum_sum16': word(2),
        'parameter_blocks_sum16': word(4),
        'protection_field': _protection(protection),
        'title': title.rstrip(' '),
        'latch': latch,
        'memory_areas': _memory_areas(word),
        'plc_system_1': {
            'raw': system,
            'run_terminal_enabled': bool(system & 0x80),
            'run_terminal_input': f'X{system & 0xF:o}' if system & 0x80 else None,
            'modem_index': system >> 8 & 0xF,
            'battery_less_drive': bool(system & 0x4000),
            'flag_bit12': bool(system & 0x1000), 'flag_bit14': bool(system & 0x4000),
            'evidence': 'battery-less drive = bit 14: GX sample on the bench CPU 2026-11-23; '
                        'bit 12 is the other converter variant, meaning not confirmed'},
        'ch1': _ch1(word(0x52), header[0x54], header[0x55]),
        'unmapped_hex': {f'0x{a:02X}': header[a:b].hex() for a, b in UNMAPPED},
        'evidence_level': EVIDENCE,
    }
    warnings = []
    if info['protection_field']['keyword_set']:
        warnings.append('a keyword is set; header.bin holds it in clear: keep it private')
    elif info['protection_field']['state'] == 'other':
        warnings.append('keyword field is neither blank nor a keyword: unknown content')
    areas = info['memory_areas']
    if areas['parameter_blocks']:
        warnings.append(f"{areas['parameter_blocks']} parameter blocks follow the header: "
                        'params reads only the 92-byte header')
    if not areas['parameter_blocks_known']:
        warnings.append('parameter block count is not one GX writes: unknown layout')
    if not areas['offsets_consistent']:
        warnings.append('memory area offsets do not match the block counts')
    if system & 0x4000:
        warnings.append('Battery Less Drive is set in PLC System(1): '
                        'latched values may not survive power loss')
    elif system & 0x1000:
        warnings.append('PLC System(1) bit 12 is set (battery-less mode candidate): '
                        'latched values may not survive power loss')
    info['warnings'] = warnings
    return info


def encode_latch(header, latch):
    """Return a copy of header with latch ranges replaced (offline test helper only)."""
    data = bytearray(header)
    for name, offset, _, encode, _ in LATCH_FIELDS:
        if name in latch:
            struct.pack_into('<HH', data, offset, encode(latch[name]['start']),
                             encode(latch[name]['end']))
    return bytes(data)
