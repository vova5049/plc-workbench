# Online program change (not qualified)

`fx3u online-change IMAGE --expected-sha256 --port --wire-log --out-dir` reads the live
program and plans a change in RUN. Plan only; `--execute` also needs `--unqualified`.

Model (static reading of the GX Works2 FX communication unit): 1–32 same-size patches of
at most 5 words; for each patch GX reads the current words, refuses when they differ, writes
the new words and reads them back. No STOP, no length change. GX uses an `EE`-prefixed
write instead of `E1` only when D8394/D8395 report a flash memory variant; the bench CPU
(D8003 = 0x10 built-in memory, D8394 = 1) takes the `E1` path.

Own safety rule: patches after the running END go first; at most one patch may touch the
executed program, so the switch is one write frame (`--allow-non-atomic` lifts this).
Any read-back mismatch writes back the old words, last patch first.

**Bench result (2026-11-23):** appending `LD M8000 / OUT M255` over the NOPs after END was
one 6-byte patch. The CPU acknowledged the `E1` frame in RUN but the words did not change;
the tool detected the read-back mismatch, wrote the old words back and the program SHA was
unchanged (RUN, no error). A step GX performs before this call is still unknown. Next step:
passive trace of a GX ladder-editor *online program change*.
