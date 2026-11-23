"""Read-only decoder for the FX3U parameter header (92 bytes at 0x18000).

Evidence: one CPU 3.11 header compared field by field with the GX Works2
FX Parameter dialog of the project read from the same CPU. Each mapped field
matched that single sample; fields that were zero/default in the sample stay
unmapped and are returned as raw bytes. See docs/parameters.md.
"""
import struct

HEADER_SIZE = 92
EVIDENCE = 'single_sample_gx_oracle'

# name, word offset of start (end follows), decode(raw)->number, encode(number)->raw,
# range that GX Works2 allows for the latch setting of this device.
LATCH_FIELDS = (
    ('M', 0x30, lambda v: v - 0x800, lambda n: n + 0x800, (0, 1023)),
    ('S', 0x34, lambda v: v, lambda n: n, (0, 999)),
    ('C16', 0x38, lambda v: v - 0xE00, lambda n: n + 0xE00, (0, 199)),
    ('C32', 0x3C, lambda v: v - 0xE00, lambda n: n + 0xE00, (200, 255)),
    ('D', 0x40, lambda v: v // 2 if v % 2 == 0 else -1, lambda n: 2 * n, (0, 511)),
)
TITLE = slice(0x08, 0x30)
UNMAPPED = ((0x04, 0x08), (0x44, HEADER_SIZE))


def decode_parameters(header):
    """Return decoded fields; raise ValueError for any value outside the sample's encoding."""
    if len(header) != HEADER_SIZE:
        raise ValueError('Parameter header must be 92 bytes')
    word = lambda offset: struct.unpack_from('<H', header, offset)[0]
    title = header[TITLE]
    try:
        text = title.decode('ascii')
    except UnicodeDecodeError:
        raise ValueError('Title is not ASCII; unknown parameter encoding') from None
    latch = {}
    for name, offset, decode, _, (low, high) in LATCH_FIELDS:
        start, end = decode(word(offset)), decode(word(offset + 2))
        if not (low <= start <= high and low <= end <= high and start <= end):
            raise ValueError(f'{name} latch words 0x{word(offset):04X}/0x{word(offset+2):04X} '
                             'are outside the observed encoding')
        latch[name] = {'start': start, 'end': end}
    return {
        'memory_capacity_steps': word(0) * 1000,
        'checksum_sum16': word(2),
        'title': text.rstrip(' '),
        'latch': latch,
        'unmapped_hex': {f'0x{a:02X}': header[a:b].hex() for a, b in UNMAPPED},
        'evidence_level': EVIDENCE,
    }


def encode_latch(header, latch):
    """Return a copy of header with latch ranges replaced (offline test helper only)."""
    data = bytearray(header)
    for name, offset, _, encode, _ in LATCH_FIELDS:
        if name in latch:
            struct.pack_into('<HH', data, offset, encode(latch[name]['start']),
                             encode(latch[name]['end']))
    return bytes(data)
