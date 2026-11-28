# FX3U real-time clock

`fx3u rtc-read --port --wire-log` reads D8013–D8019 (seconds, minutes, hour, day, month,
year, day of week 0 = Sunday) after checking M8018 (clock present), and reports M8019
(clock error). Read only.

`fx3u rtc-set --port --wire-log (--pc-time | --time ISO | --adjust SECONDS) [--execute]`
sets the clock in RUN, without STOP. Without `--execute` it only shows the frames.
`--time` is local time without a time zone, 1980–2079; it is checked before the port is
opened. A year register of 100–1979 is reported as a clock error.

Sequence (passive trace of GX Works2 *Online → Set Clock* on the bench CPU 3.11):

1. M8018 must be ON;
2. FORCE ON M8015 (clock stop and preset): extended force `E7`, address `0x6000 + n − 8000`
   little endian (the same command as STOP, which forces M8037);
3. D8018 tells whether the year has 2 or 4 digits;
4. one extended write `E10 0x801A`, 14 bytes, binary values (not BCD);
5. FORCE OFF M8015 (`E8`): the clock starts with the new values;
6. M8019 must be OFF.

Special bits are read from the M8000+ image (area 0, `0x8C00`). The client allows only
these special writes: FORCE of M8015 and the D8013–D8019 block. The client attempts release even when the first FORCE loses its ACK.
The release result records read-back of M8015 or an unknown state.
Successful verification also requires the weekday to match the read-back date.

Evidence (bench, 2026-11-23): `rtc-set --adjust 600` moved the clock 23:08:49 → 23:18:49,
drift 0 s, M8019 OFF; `--adjust -600` restored the original offset. CPU stayed in RUN,
no error.
