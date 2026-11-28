# Full read-only backup (`backup`)

Reads in RUN span multiple scans and do not form an atomic snapshot.

One command reads everything this tool can read from the CPU into one new directory.
Nothing is written to the CPU and the RUN/STOP state is not changed.

```bash
fx3u backup --port COM6 --wire-log logs/backup.jsonl --out-dir backup/2026-11-26
```

## Contents

| File | Content |
|---|---|
| `header.bin`, `params.json` | 92-byte parameter header at 0x18000 and its decoding (`params`) |
| `program.bin`, `program.il` | Program window: the full 32,000 bytes when the header is the qualified layout, otherwise the default region (`dump`) |
| `retain/` | Latched device values in the `retain-dump` layout; `retain-restore` and `retain-compare` accept this directory |
| `clock.json` | Real-time clock (`rtc-read`) |
| `diagnostics.json` | D8000-D8017 and D8060-D8069 (`diagnostics`); `errors` names each non-zero error register and its code group |
| `backup.json` | Report: SHA-256 of each file, errors, RUN state before and after |

## Report

- `ok` is true only when every part was read and the header read at the end equals the
  header read at the start. The header holds the program checksum, so a program change
  during the backup gives `header_unchanged: false`; the second header is then saved as
  `header-after.bin`.
- A part that fails (for example no clock: M8018 OFF, or a link error) is recorded in
  `errors`; the other parts are still read and saved. The command then exits with code 2.
- `program.il` is a convenience. If the decoder cannot read the program, the report has
  `program.il_error` and `program.bin` is still the backup.

## Not included

Parameter blocks after the header, comment blocks, device values that are not latched,
and the memory cassette. Nothing restores parameters or comments.
