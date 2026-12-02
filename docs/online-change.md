# Online program change

`fx3u online-change IMAGE --expected-sha256 SHA --port --wire-log --out-dir [--execute]`
changes the program in RUN, without STOP. Without `--execute` it reads the live program and
shows the planned frame only.

Protocol (passive trace of a GX Works2 ladder *online program change*, bench CPU 3.11,
2026-11-23):

1. `F8` answers the address of END in the running program (5 hex digits);
2. `FC` + address (5 hex) + old length (4 hex) + new length (4 hex) + new bytes replaces one
   block; the length may change, the CPU moves the rest of the program;
3. M8105 (write during RUN) is ON until the CPU has applied it (`F501` status read);
4. `F8` answers the new END address; the block is read back.

The tool sends one `FC` frame: from the first instruction that differs to the last one.
When the change touches END it starts one instruction earlier and keeps END inside the
block, as GX does (the bench frame was byte-identical to GX's). Block limit: 64 bytes
(larger changes: `deploy`). Before the frame: live SHA equals `--expected-sha256`, END
address and old bytes as planned. Execution requires RUN and a diagnostic baseline.
After the frame, the tool checks M8105, END and the full candidate image. It also
requires RUN and checks for new diagnostic errors against the baseline.
If program verification fails, recovery checks RUN, the changed block and END
before attempting the reverse frame. The report distinguishes the rollback attempt,
its ACK, and verification of the complete original image and original END.
Only verified rollback sets `rolled_back`.

Once execution creates the output directory, it writes `report.json` on preflight
refusal, failure, interruption and success. The `status` values are `refused`,
`write failed`, `cpu check failed` (program written and verified, but the CPU is not RUN
or shows a new error; no rollback), `uncertain` and `ok`. Read failures are recorded in
`read_errors`.

A plain extended write `E1` into the program area in RUN is acknowledged but not applied;
the CPU needs `FC`.

Evidence (bench, 2026-11-23): GX appended `LD M8000 / OUT M255`; the program read back
equalled the toolkit's own encoding. The toolkit removed the rung, appended it again
(M255 0 → ON) and removed it again; each time RUN, no error, program SHA as planned.
The final program equals the one before the test.

Not covered: GX also writes its project metadata into CPU memory during an online change;
the toolkit does not.

Second CPU (FX3U 3.21, 2026-12-02, production program 8,084 B): `--full-region` (new) uses the
32,000-byte layout. One FC frame appended `LD M8000 / OUT M255` (12 → 16 B at the END block):
status `ok`, program SHA as planned, RUN, no new error, outputs unchanged; M255 read ON. The
reverse frame restored the exact image (full-region SHA equal to before). A removed coil keeps its
last state: M255 stayed ON until written 0.
