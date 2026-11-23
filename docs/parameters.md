# FX3U parameters and latched values

`fx3u params` reads the 92-byte header at `0x18000` and decodes it. `fx3u retain-dump`
uses the decoded latch ranges to back up latched device values. Both commands only read:
no write, no STOP/RUN. `params-decode` and `retain-compare` work offline.

## Header fields

Little-endian 16-bit words. Evidence levels:

- **sample**: one CPU 3.11 header compared with the GX Works2 FX Parameter dialog of the
  project read from that CPU;
- **static**: layout derived offline from the GX Works2 parameter converter (both directions,
  common format to CPU format and back), without running it or copying it;
- **hypothesis**: position known, name or meaning not confirmed by a non-default sample.

| Offset | Field | Encoding | Evidence |
|---|---|---|---|
| 0x00 | Memory capacity | code 2/4/8/16/32/64 = thousands of steps; other codes refused | static + sample |
| 0x02 | Program checksum | sum16 maintained by the CPU (see layout checks) | static + sample |
| 0x04 | Item of unknown meaning | 16-bit, reported as `item_0x04` | static |
| 0x08–0x0F | Protection field | 8 bytes, spaces when blank; GX reads it separately before a program read. Likely the keyword | hypothesis |
| 0x10–0x2F | Title (PLC Name) | 32 ASCII bytes, space padded | static + sample |
| 0x30 / 0x32 | M latch start / end | bit address `0x800 + n` | static + sample |
| 0x34 / 0x36 | S latch start / end | `n` | static + sample |
| 0x38 / 0x3A | C 16-bit latch start / end | bit address `0xE00 + n` | static + sample |
| 0x3C / 0x3E | C 32-bit latch start / end | bit address `0xE00 + n` | static + sample |
| 0x40 / 0x42 | D latch start / end | byte offset `2 × n` | static + sample |
| 0x44 / 0x48 / 0x4C | Area offsets | computed from capacity and the block counts | static |
| 0x46 / 0x4A / 0x4E | Block counts: comments / file registers / special function | byte value | static position, names hypothesis |
| 0x50 | PLC System(1) | bit 7 RUN-terminal input enabled, bits 0–3 its X number; bits 8–11 modem index; bit 12 or 14 (converter variant) a flag, likely battery-less mode | static |
| 0x52 | CH1 communication format | D8120-style word (b0 data bits, b1–2 parity, b3 stop bits, b4–7 baud, high byte flags); 0 = not configured | static |
| 0x54 / 0x55 | CH1 station / timeout bytes | byte values | hypothesis |
| 0x06–0x07, 0x56–0x5B | not written by the converter | raw | — |

The decoder refuses an unknown capacity code, latch values outside the GX latch-setting
ranges (M 0–1023, S 0–999, C16 0–199, C32 200–255, D 0–511), an end before its start, an
odd D offset and a non-ASCII title. A refusal means "unknown encoding", not "invalid PLC".
It warns when the protection field is not blank and when a PLC System(1) flag is set,
because battery-less mode would change what survives a power loss.

## Latched values

`retain-dump` reads each latch range through the legacy device map:

| Device | Base | Element |
|---|---|---|
| D0–D511 | 0x1000 | 2 bytes |
| M0–M1023 | 0x0100 | 1 bit |
| S0–S999 | 0x0000 | 1 bit |
| C0–C199 (16-bit value) | 0x0A00 | 2 bytes |
| C200–C255 (32-bit value) | 0x0C00 | 4 bytes |

Qualified on the bench CPU (2026-11-23): D0–D399, M0–M1023, S0–S999, C0–C199 and
C200–C255. Evidence: live GX Works2 monitor values equal `retain-dump` values at every
non-zero position checked, and a GX write of S500/S999 changed exactly those two values.
Each span is one contiguous read, so correct values at known positions confirm its base
and stride. Spans beyond these bounds (D400–D511) are marked `unverified_map`. Fixed latch ranges (M1024–M7679, S1000–S4095,
D512–D7999, R) are outside this map; the report lists them under `not_supported`.

## Not covered

Parameter writes, restore of latched values, comments, keyword protection and memory
cassette detection.
