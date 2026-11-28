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
| 0x04 | Parameter block checksum | sum16 of the parameter-block words (0 when there are none) | static |
| 0x08–0x0F | Keyword (8 characters) | spaces = none; 8 characters `0–9`/`A–F` = keyword set; stored in clear. Reported only as a state | static |
| 0x10–0x2F | Title (PLC Name) | 32 ASCII bytes, space padded | static + sample |
| 0x30 / 0x32 | M latch start / end | bit address `0x800 + n` | static + sample |
| 0x34 / 0x36 | S latch start / end | `n` | static + sample |
| 0x38 / 0x3A | C 16-bit latch start / end | bit address `0xE00 + n` | static + sample |
| 0x3C / 0x3E | C 32-bit latch start / end | bit address `0xE00 + n` | static + sample |
| 0x40 / 0x42 | D latch start / end | byte offset `2 × n` | static + sample |
| 0x44 / 0x48 / 0x4C | Area offsets | computed from capacity and the block counts; the decoder checks them | static |
| 0x46 | Parameter blocks after the header | 0, 1, 8, 9, 18, 19, 26 or 27 blocks of 1000 B | static (both directions + GX read) |
| 0x4A / 0x4E | File register / comment blocks | 1000 B (500 steps) per block | static position; names by record type and elimination |
| 0x50 | PLC System(1) | bit 7 RUN-terminal input enabled, bits 0–3 its X number; bits 8–11 modem index; **bit 14 Battery Less Drive** (bench sample); bit 12 is the same GX setting in the other converter variant | bit 14: GX sample; rest static |
| 0x52 | CH1 communication format | D8120 layout: b0 data bits, b1–2 parity, b3 stop bits, b4–7 baud, b8 header, b9 terminator, b10–12 control line, b13 sum check, b14 protocol, b15 format 1/4; 0 = not configured | static (each bit at its D8120 position) |
| 0x54 / 0x55 | CH1 station / timeout bytes | byte values | hypothesis |
| 0x06–0x07, 0x56–0x5B | not written by the converter | raw | — |

The decoder refuses an unknown capacity code, latch values outside the GX latch-setting
ranges (M 0–1023, S 0–999, C16 0–199, C32 200–255, D 0–511), an end before its start, an
odd D offset and a non-ASCII title. A refusal means "unknown encoding", not "invalid PLC".
It warns when a keyword is set, when the keyword field holds other bytes and when a PLC
System(1) flag is set, because battery-less mode would change what survives a power loss.

## Memory blocks (static)

Memory is counted in blocks of 1000 bytes (500 steps); capacity code `c` gives `2c`
blocks. The GX parameter converter (both directions) and the GX read of parameters agree:

- Word 0x46 is the number of parameter blocks stored after the 92-byte header. GX reads
  `92 + 1000 × n` bytes as the parameters. GX writes only 0, 1, 8, 9, 18, 19, 26 or 27:
  sums of an 8-block area, an 18-block area and one 1000-byte block (names of these
  areas are not confirmed; the GX dialog offers 8-block and 18-block settings).
- Word 0x04 is the sum16 of those parameter-block words.
- Word 0x4A comes from the common-format record that holds the file-register setting,
  word 0x4E from an FX-only record; by elimination 0x4E is the comment area.
- Program blocks = `2c − (0x46 + 0x4A + 0x4E)`. Below 64k steps the converter sets
  0x44 = `program × 1000 + 0x60`, 0x48 = 0x44 + `1000 × 0x46`, 0x4C = 0x48 + `1000 × 0x4A`,
  each only when its count is not 0. At 64k steps the same offsets are in blocks.

`params` reports `memory_areas` with these counts and `offsets_consistent`. It warns when
parameter blocks exist, because it reads only the header, when the count is not one GX
writes and when the offsets do not match. All bench headers have no blocks and pass.

## Keyword field

`params` reports only the state of the field at 0x08–0x0F (`blank`, `keyword_set`,
`other`), never its value. `header.bin` holds the raw bytes: keep it private. Keyword
protection is out of scope.

## Latched values

`retain-dump` reads the parameter latch ranges at the addresses GX Works2 itself uses in
*Read from PLC → Device Memory* (extended area 0), except 32-bit counters:

| Device | Read | Element |
|---|---|---|
| D0–D511 | area 0, `0x4000` | 2 bytes |
| M0–M1023 | area 0, `0x8800` | 1 bit |
| S0–S999 | area 0, `0x8CE0` | 1 bit |
| C0–C199 (16-bit value) | area 0, `0x0A00` | 2 bytes |
| C200–C255 (32-bit value) | legacy map, `0x0C00` | 4 bytes |

Evidence (bench CPU, 2026-11-23): GX monitor values equal `retain-dump` values at every
non-zero position checked (D, M, C16, C32); GX writes of S500/S999 changed exactly those
values; the passive GX read trace used the same area-0 addresses, and its data equalled
`retain-dump`. The earlier legacy-map read (D `0x1000`, M `0x0100`, S `0x0000`) gave
the same values for D0–D399, M0–M1023 and S0–S999.

Fixed latch ranges use read-only extended device reads `E0<area>` (address 4 hex digits,
count up to 254 B). The client accepts only windows the bench CPU answered with data:
area 0 `0x0000–0x84F3` and `0x8800–0x99C9`, area 6 `0x0000–0xFFFF`.

| Range | Read | Evidence |
|---|---|---|
| D512–D7999 | area 0, `0x4000 + 2 × n` | D100–D120, D514/D516, D611–D630 equal GX values |
| M1024–M7679 | area 0, bit-packed from `0x8800` | GX write M1024/M7679 ON changed exactly those bits; M0–M1023 there equal the legacy map |
| S1000–S4095 | area 0, bit-packed from `0x8CE0` | GX write S1000/S4095 ON changed exactly those bits |
| R0–R32767 | area 6, `2 × n` | GX write R0 = 12345 and R32767 = 23456 read back at `0x0000` and `0xFFFE` |

| T246–T255 (retentive timers) | area 0, `0x1000 + 2 × n` | GX *Read from PLC → Device Memory* reads T0–T511 at this address; values were 0 on the bench |

A passive trace of GX Works2 *Read from PLC* (parameters and device memory) showed GX
reading M, S, T, C0–C199 and D at exactly these area-0 addresses; GX's data and
`retain-dump` agreed on all 18 664 compared values. GX's default device-memory read does
not include C200–C255; `retain-dump` reads them through the legacy map.

`fx3u retain-ranges` lists which devices are retentive now: the parameter latch ranges
(source `parameters`) and these fixed ranges (source `fixed`), each with its map status,
plus Battery Less Drive from PLC System(1).

All test writes were reset to 0; a full `retain-dump` afterwards matched the earlier dump
for every common value, and every new S/R value was 0. Area 0 below `0x0400` also holds a
second, shorter M/S image: M1024 at `0x0080` and S1000 at `0x02FD` followed the writes,
M7679 and S4095 did not (hypothesis: M from `0x0000`, S0–S1023 from `0x0280`).
`retain-dump` uses the full image at `0x8800`.

## Restore plan (no write)

`fx3u retain-restore-plan BACKUP_DIR CURRENT_DIR` compares two `retain-dump` directories
and lists the write frames that would bring the current values back to the backup:
only changed elements, at most 64 bytes per frame, whole words for D/C/R/T, and for bit
devices whole bytes in which bits outside the latch range keep their current state. It
refuses when the latch ranges or read spans differ. The write command mirrors the read
(`E1<area>` for `E0<area>`, `1` for the legacy map). Write evidence covers D, M and S
with `E10`, R with `E16`, and C32 with the legacy frame. C16 and T lack write evidence.

## Restore

`fx3u retain-restore BACKUP_DIR --port --wire-log --out-dir [--execute] [--leave-stopped]`
reads every span in the current mode (saved to `before/`, about 3 minutes with R), writes
`plan.json` and stops there without `--execute`. It refuses a plan with any frame whose
device family lacks write evidence unless the caller selects `--allow-unqualified`. With `--execute` it sends STOP (when
RUN), re-reads each planned frame and aborts without writing if the program changed it
after planning, and writes each frame with read-back. Default `--verification strict`
reads all retained values once more in STOP after the writes and compares them with the
backup before RUN; a failed comparison leaves the CPU stopped. This full read makes STOP
last minutes, not seconds: the report gives `full_read_estimate_s` (about 180 s for the
default FX3U ranges at 9600 baud, transmission only). If a write fails, the written frames
get their before-bytes back with read-back of each frame, then RUN. Explicit `--verification fast` performs
the full comparison after the mode transition and records this order in the report. Values outside the frames are not written: they equalled the backup
when planned. After a failure that follows a write, the before-bytes of the written frames
are written back, then RUN. Writes go only to device images (C, T, D, M, S, R), never to
special devices; legacy writes only to the C200–C255 value image. Status: bench run on the
qualified CPU using the earlier per-frame verification path restored D7000, R100 and C230 with STOP 0.44 s (evidence: restore_20261123);
failure paths are covered by host tests with injected faults.

## Not covered

Parameter writes, parameter blocks after the header, comments, file registers in program
memory, keyword protection and memory cassette detection.

## Second parameter sample (bench, 2026-11-23)

With the owner's consent GX wrote a sample (title `SAMPLE-2 TEST`, M latch 600–700, D latch
0–511, Battery Less Drive on). `fx3u params` decoded every changed field; Battery Less Drive
is bit 14 of the PLC System(1) word. The word at 0x02 did not change, so it belongs to the
program checksum, not to the parameters. The original parameters were written back and the
header was byte-identical to the one read before the test.

**Lesson:** at STOP→RUN the CPU clears devices outside the latch ranges. With the narrower
sample range M513/M518/M520/M524 were cleared; `retain-restore` brought them back from the
dump taken before the test (STOP 0.24 s). Take a `retain-dump` before any parameter change.
