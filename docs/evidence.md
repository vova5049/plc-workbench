# Hardware evidence

What has actually been executed on a real PLC, and what it proves. Raw traces, images and
the user program they came from are **private** and are not part of this repository; this page
summarises method and results. Evidence levels used across the project:

| Level | Meaning |
|---|---|
| `manual_documented` | Mitsubishi documents the instruction for FX3U. Says nothing about this encoder. |
| `encoder` | `fx3u compile` can encode the listed operand forms (unit-tested). |
| `present_in_captured_user_program` | The form appears in a real program that compiles byte-identically to the PLC read-back. Proves encoding, not isolated semantics. |
| `functionally_tested_subset` | A small dedicated test ran on the CPU and its effect was read back. Only the listed cases. |

**Tested hardware (all evidence below):** one FX3U main unit, transistor (MT) outputs, version
reply `f75e` (reported by GX Works2 as CPU 3.11), USB-to-RS-422 programming cable on Windows,
9600 bps 7E1. Nothing here has been tested on any other unit, CPU version or cable.

## <a id="captured_user_program_20261107"></a>Byte-identical compile of a real program

- A 1585-instruction / 2977-step user program (GX Works2 IL CSV export) compiled with
  `fx3u compile-csv` reproduces the 6096-byte program region read from the PLC **byte for byte**.
- The same region was read independently by GX Works2 and twice by this client: identical SHA-256.
- Re-run privately with `FX3U_PRIVATE_CORPUS=<manifest.json>` (`tests/test_private_corpus.py`).

## <a id="toolchain_trial_20261107"></a>New rung executed without GX

Source IL → bytecode → STOP → RAM write (changed blocks only) → read-back compare → RUN → read result:

| Step | Result |
|---|---|
| New program | original logic + `LDI M239 / MOV K123 D120` before END (1587 instructions, 2983 steps) |
| Execution | D120 = 0 before; three independent reads during RUN = 123 |
| Restore | separately compiled `MOV K0 D120` → 0; original image restored and verified, CPU RUN |
| STOP window | ≈1.58 s per deployment (one changed block) |

That timing belongs to the deployment path used in the recorded trial. It does
not measure the current complete-image verification in STOP; see
[deployment timing](deployment-timing.md) for response-data lower bounds and the
bench measurement still required for the current implementation.

A first attempt checked RUN too early and correctly restored the original; the client now waits
up to 2 s for the RUN transition without re-sending the command (regression test included).

## <a id="internal_lab_20261107"></a>Instruction lab (internal devices only)

Program: `examples/instruction_lab.il` appended to the original program; no physical outputs.
Preflight required all scratch devices (M239–M251, T48, C0, D121) to be zero and unused.

Observed: C0 counted 6, 7, 8, 9, 10 and its contact turned on at the preset; SFTL filled the
8-bit window M241–M248 (63 → 127 → 255); ROL produced successive powers of two and wrapped
32768 → 1 (rotate, not shift); T48 (100 ms base, K20) cycled 0–19 with an estimated period of
1.6–2.4 s, limited by PC polling resolution. Afterwards scratch devices were reset, the
original image restored, CPU RUN.

## <a id="held_counter_20261107"></a>Counter with a permanently true condition

`OUT C0 K3` driven by M249 held at 1 for thousands of scans: C0 = 1 in every sample. The counter
counts rising edges of its condition, not scans. Scratch reset and original restored afterwards.

## Not established

Other CPU versions or memory layouts; automatic detection of program capacity; parameter
fields that were default in the single sample; parameter writes; comments; restore of latched
device values; legacy-map addresses D400–D511; positioning/high-speed instructions; multi-PLC wiring.

## <a id="power_cycle_20261123"></a>Program retention after a power cycle — 2026-11-23

Same qualified CPU, battery reported OK (D8005). A full-region `deploy` added one rung that
writes an unused D register every scan; `compare` confirmed the candidate. The owner removed
CPU power for at least 30 s (POWER and RUN LEDs off) and restored it. After power-up the
full-region image still equalled the candidate (header checksum valid, RUN, no error relay)
and the marker register held the expected value. The original image was then restored and
verified. Each full-region deploy STOP lasted about 71.8 s (32,000 bytes, current
full-image verification path). Whether a memory cassette is fitted was not established.

## <a id="parameters_20261123"></a>Parameter header — 2026-11-23

GX Works2 *Read Parameter* reads parts of the 92-byte header at `0x18000`; the block at
`0x08000` mirrors special registers D8000+. The header of the qualified CPU was compared
field by field with the GX Works2 FX Parameter dialog of the project read from that CPU.
Capacity, title and five latch ranges (including a non-default D range) matched. One
sample only: see [parameters](parameters.md). `params` and `retain-dump` then read the
CPU without writes; latched D/M values agreed with an independent raw read.

## extended_codec_campaign_20261107

Independent encoder/decoder, calibrated offline against a locally installed
converter and checked against the captured real program (full 32,000-byte
conversion round-trip; IL to 5,954-byte executable prefix). The extended profile
covers all 250 inventory base entries through canonical forms and 528 runtime
mnemonics. The private campaign checks 73,404 byte matches and 31,154 matching
rejections. Encoding evidence is separate from CPU/physical qualification.

The internal-only CPU trial passed signed arithmetic, double-word operations,
rotations, bit groups, BCD/BIN, Z-indexing, float addition, sine, timer and counter
checks. The original image, scratch state and RUN were restored and verified.
An earlier trial's same-scan counter-reset criterion failed; its result was
retained rather than relabeled as a pass. See `extended-codec.md` for limitations.

The maximum-length 32,000-byte program ran and produced its marker. A shorter
program cleared the marker, then the original full program, header, scratch and
RUN were restored and verified. Header bytes 2:4 are the observed CPU-maintained
sum16; static layout fields and the program checksum are validated separately.
The scan model reproduced both internal CPU samples, including the earlier
same-scan counter-reset outcome. This does not qualify every hardware function.

## RUN-BENCH-20261114
Selected RUN writes and restored device/output state are documented in
[the bench record](bench-qualification-20261114.md). Raw traces and real user
programs are retained privately. Qualification is limited to the listed forms.

## <a id="address_map_20261123"></a>Latched-value address map — 2026-11-23

Same qualified CPU. `retain-dump` was compared with the GX Works2 Device/Buffer Memory
Batch Monitor, which was shown to read live data (it displayed a marker value written that
day). All non-zero values on the compared pages matched: D110–D120, D200–D220, D300–D319,
D352–D371, M500–M700, C100–C119 (16-bit) and C230–C249 (32-bit). S500–S999 held only zeros,
so GX *Modify Value* set S500 and S999 ON: `retain-compare` reported exactly those two
changes; after GX reset them the values matched the baseline again. The program does not
use S. CPU remained RUN without error. Observation: after GX closed its connection, the
first ENQ was answered with NAK twice; the client now retries ENQ once after NAK.

## <a id="fixed_latch_20261123"></a>Extended device area — 2026-11-23

Read-only probes on the same CPU: `E00` address `0x4000 + 2n` returned Dn (D100, D101,
D110, D120 equal the legacy map; D514, D516 and D611–D630 equal GX monitor values);
`E00 0x0000–0x007F` equals legacy M0–M1023 byte for byte. A full scan answered
`0x0000–0x84F3` and `0x88EC–0x99C9` and refused the rest. No write was made.

## <a id="fixed_latch_writes_20261123"></a>Fixed latch write/reset test — 2026-11-23

With the owner's consent, GX Works2 *Modify Value* set M1024, M7679, S1000, S4095 ON and
R0 = 12345, R32767 = 23456, then reset all to 0. Full area-0 scans before and after showed
only those bits changed (plus special relays M8008–M8015, which change on their own). R
was not in area 0; `E06` returned R0 at `0x0000` and R32767 at `0xFFFE`. A read-only probe
of area codes 2–9 at address 0: areas 2–4 returned `FFFF`, area 5 `0000`, area 7 only ACK
(no data; not used again), areas 8–9 NAK. CPU stayed RUN with no error. After a GX
monitoring session, ENQ was answered with NAK for up to ~0.3 s.

## <a id="gx_read_trace_20261123"></a>GX Works2 Read from PLC — passive trace, 2026-11-23

Read-only hooks on the GX process recorded *Read from PLC* with parameters and device
memory selected (R excluded). GX read the extended device area 0 at: M0–M7679 `0x8800`,
S0–S4095 `0x8CE0`, T0–T511 `0x1000`, C0–C199 `0x0A00`, D0–D7999 `0x4000`, D8000–D8511
`0x8000`, M8000–M8511 `0x8C00`; 254-byte blocks. Before that it read the parameter header
pieces, the protection field (`0x18008`, 8 bytes) and the word at area-0 `0x8152` (D8169;
0 on the bench). One further command (prefix `EE`, 8-byte reply of `FF`) is not identified.

## <a id="write_20261123"></a>Extended-area write — 2026-11-23

C16 and T have no qualified write in this record.

With the owner's consent, on devices the program does not use: `E16` wrote R100 = 0x1234,
`E10` wrote D7000 = 0x5678, the M7000–M7007 byte = 0x81 and the S2000–S2007 byte = 0x01.
Each write was ACKed and its read-back equalled the data; the GX monitor showed R100 =
4660, D7000 = 22136, M7000 and M7007 ON, S2000 ON. The same command wrote 0 back; a full
`retain-dump` then equalled the dump before the test and the CPU stayed RUN without error.

## <a id="restore_20261123"></a>Legacy counter write and retain-restore — 2026-11-23

With the owner's consent: the legacy frame `1` wrote C230 (32-bit, unused) = 74565; read-back
and the GX monitor showed 74565; it was written back to 0. Then, from a fresh baseline dump,
R100, D7000 and C230 were given test values and `retain-restore --execute` restored the
baseline: 3 frames (`E16`, `E10`, legacy `1`), STOP 0.44 s, back to RUN. A full
`retain-dump` afterwards equalled the baseline; no error. After a GX session the first
exchange can also be a stray ACK instead of data; a second connection worked.

## <a id="param_sample_20261123"></a>GX parameter write — sample and observed sequence, 2026-11-23

Passive trace of GX *Write to PLC → Parameter* (owner consent): after status reads and the
protection-field read, GX asked for STOP, wrote the whole 92-byte header with `E1` at
`0x18000`, sent a short command `E67` (ACK), wrote the word at `0x18002` again with its
current value, sent one further `EE`-prefixed command (ACK) and RUN. The meaning of `E67` and
of the `EE` command is not established. The sample and its reversal are described in
docs/parameters.md (*Second parameter sample*).

## <a id="rtc_20261123"></a>Real-time clock set in RUN, 2026-11-23

Passive GX *Set Clock* trace and `fx3u rtc-set` on the bench CPU: M8015 hold (`E7`/`E8`),
D8013–D8019 in one `E10` write, M8019 off. +600 s and −600 s, drift 0 s, RUN, no error.
See docs/rtc.md.

## <a id="twr_20261202"></a>TWR from a program, 2026-12-02

A user FX3U CPU in RUN ran a deployed program with `LD= D87 K1`, `TWR D80`, `LD= D87 K1`,
`MOV K0 D87` (mnemonic code `0x015E` = 2·167 + 16, as the other FNC codes). An external node wrote
local NTP time to D80–D86 (4-digit year, as D8018 held) and D87 = 1. The program cleared D87 within
the next poll (100 ms); the clock read back from D8013–D8019 then differed from NTP by 1 s (before:
28 224 s). One sample, one form (`TWR D`), no range or error cases. The simulator models the same
register order.

## <a id="online_change_20261123"></a>Online program change in RUN, 2026-11-23

`E1` into the program area in RUN: acknowledged, not applied, rolled back. Passive GX trace
showed `F8` / `FC` / M8105; `fx3u online-change` with `FC` added and removed a rung twice in
RUN, no error, final program equal to the one before. See docs/online-change.md.
