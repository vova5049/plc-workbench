# FX3U parameters and latched values

`fx3u params` reads the 92-byte header at `0x18000` and decodes it. `fx3u retain-dump`
uses the decoded latch ranges to back up latched device values. Both commands only read:
no write, no STOP/RUN. `params-decode` and `retain-compare` work offline.

## Header fields

Little-endian 16-bit words. Evidence level `single_sample_gx_oracle`: one CPU 3.11 header
compared with the GX Works2 FX Parameter dialog of the project read from the same CPU.

| Offset | Field | Encoding |
|---|---|---|
| 0x00 | Memory capacity | thousands of steps (16 → 16000) |
| 0x02 | Program checksum | sum16 maintained by the CPU (see layout checks) |
| 0x04–0x07 | not mapped | zero in the sample |
| 0x08–0x2F | Title (PLC Name) | ASCII, space padded |
| 0x30 / 0x32 | M latch start / end | bit address `0x800 + n` |
| 0x34 / 0x36 | S latch start / end | bit address `n` |
| 0x38 / 0x3A | C 16-bit latch start / end | bit address `0xE00 + n` |
| 0x3C / 0x3E | C 32-bit latch start / end | bit address `0xE00 + n` |
| 0x40 / 0x42 | D latch start / end | byte offset `2 × n` |
| 0x44–0x5B | not mapped | zero/default in the sample: comment and file-register capacity, battery-less mode, modem, RUN terminal, CH1/CH2 settings are expected here or elsewhere |

The decoder refuses values outside the GX latch-setting ranges (M 0–1023, S 0–999,
C16 0–199, C32 200–255, D 0–511), an end before its start, an odd D offset and a
non-ASCII title. A refusal means "unknown encoding", not "invalid PLC". How the header
encodes "no latch range" is not known yet.

## Latched values

`retain-dump` reads each latch range through the legacy device map:

| Device | Base | Element |
|---|---|---|
| D0–D511 | 0x1000 | 2 bytes |
| M0–M1023 | 0x0100 | 1 bit |
| S0–S999 | 0x0000 | 1 bit |
| C0–C199 (16-bit value) | 0x0A00 | 2 bytes |
| C200–C255 (32-bit value) | 0x0C00 | 4 bytes |

Only D0–D127 and M0–M255 are qualified by hardware readback. Every other span is marked
`unverified_map` in `retain.json`. Fixed latch ranges (M1024–M7679, S1000–S4095,
D512–D7999, R) are outside this map; the report lists them under `not_supported`.

## Not covered

Parameter writes, restore of latched values, comments, keyword protection and memory
cassette detection.
