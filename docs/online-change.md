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
address and old bytes as planned. After it: M8105 OFF, new END address, full program
read-back equal to the candidate; otherwise the reverse `FC` frame is sent.
`report.json` is always written. `rolled_back` is true only when the reverse frame was
applied; a failed rollback or report read is listed in `read_errors`, and fields that
could not be read are `null`.

A plain extended write `E1` into the program area in RUN is acknowledged but not applied;
the CPU needs `FC`.

Evidence (bench, 2026-11-23): GX appended `LD M8000 / OUT M255`; the program read back
equalled the toolkit's own encoding. The toolkit removed the rung, appended it again
(M255 0 → ON) and removed it again; each time RUN, no error, program SHA as planned.
The final program equals the one before the test.

Not covered: GX also writes its project metadata into CPU memory during an online change;
the toolkit does not.
