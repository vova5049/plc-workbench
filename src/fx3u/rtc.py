"""FX3U real-time clock: read D8013-D8019 and set them the way GX Works2 does.

Sequence observed in a passive GX trace of *Online -> Set Clock* (bench CPU 3.11,
2026-11-23), without STOP:

1. M8018 (clock present) must be ON;
2. FORCE ON M8015 (clock stop and preset);
3. read D8018 to see whether the year is kept with 2 or 4 digits;
4. write D8013-D8019 in one extended write (seconds, minutes, hour, day, month, year,
   day of week 0 = Sunday);
5. FORCE OFF M8015 (the clock starts with the new values);
6. M8019 (clock error) must be OFF.

Values are binary words, not BCD. Special bits are read from the M8000+ image in area 0
at 0x8C00 (read already qualified for retain work).
"""
import datetime as dt

D8013 = 0x801A
M8000_IMAGE = 0x8C00
FIELDS = ('second', 'minute', 'hour', 'day', 'month', 'year', 'weekday')


class ClockError(ValueError):
    pass


def special_bit(session, number):
    offset = number - 8000
    byte = session.read_device_area(M8000_IMAGE + offset // 8, 1)[0]
    return bool(byte >> (offset % 8) & 1)


def decode(raw):
    words = [int.from_bytes(raw[i:i + 2], 'little') for i in range(0, 14, 2)]
    values = dict(zip(FIELDS, words))
    if 100 <= values['year'] < 1980:
        raise ClockError(f"Year register {values['year']} is neither 2-digit nor 1980 or later")
    four_digit = values['year'] >= 1980
    year = values['year'] if four_digit else (1900 if values['year'] >= 80 else 2000) + values['year']
    try:
        when = dt.datetime(year, values['month'], values['day'],
                           values['hour'], values['minute'], values['second'])
    except ValueError as exc:
        raise ClockError(f'Clock registers do not form a date: {values}') from exc
    return {'registers': values, 'year_digits': 4 if four_digit else 2,
            'datetime': when.isoformat(), 'weekday_ok': (when.isoweekday() % 7) == values['weekday']}


def parse_local_time(text):
    """ISO local date and time for --time; a time zone or a value out of range is refused."""
    try:
        when = dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise ClockError(f'--time is not an ISO date and time: {text}') from exc
    if when.tzinfo is not None:
        raise ClockError('--time must be local time without a time zone')
    if not 1980 <= when.year <= 2079:
        raise ClockError('FX3U clock covers 1980-2079')
    return when.replace(microsecond=0)


def encode(when, year_digits):
    if year_digits == 2 and not 1980 <= when.year <= 2079:
        raise ClockError('2-digit year mode covers 1980-2079')
    if year_digits == 4 and not 1980 <= when.year <= 2079:
        raise ClockError('FX3U clock covers 1980-2079')
    year = when.year if year_digits == 4 else when.year % 100
    words = (when.second, when.minute, when.hour, when.day, when.month, year, when.isoweekday() % 7)
    return b''.join(w.to_bytes(2, 'little') for w in words)


def read_clock(session):
    with session.lock:
        if not special_bit(session, 8018):
            raise ClockError('M8018 is OFF: no real-time clock')
        info = decode(session.read_device_area(D8013, 14))
        info['clock_error'] = special_bit(session, 8019)
        return info


def plan_set(when, year_digits):
    data = encode(when, year_digits)
    return {'datetime': when.replace(microsecond=0).isoformat(), 'year_digits': year_digits,
            'frames': ['E70F60', f'E10{D8013:04X}0E{data.hex().upper()}', 'E80F60'],
            'temporary_stop': False}


def set_clock(session, target, *, tolerance_s=3):
    """Set the clock to ``target`` (naive datetime, or a callable returning one when sent)."""
    with session.lock:
        if not special_bit(session, 8018):
            raise ClockError('M8018 is OFF: no real-time clock')
        before = decode(session.read_device_area(D8013, 14))
        digits = before['year_digits']
        try:
            session.force_special(8015, True)
            when = target() if callable(target) else target
            data = encode(when.replace(microsecond=0), digits)
            session.write_clock_registers(data)
        except BaseException as exc:
            try:
                release = _release_hold(session)
            except BaseException as release_exc:
                release = {'state': 'unknown', 'error': repr(release_exc)}
            exc.release = release
            raise
        release = _release_hold(session)
        after = decode(session.read_device_area(D8013, 14))
        error = special_bit(session, 8019)
        drift = (dt.datetime.fromisoformat(after['datetime']) - when.replace(microsecond=0)).total_seconds()
        ok = after['weekday_ok'] and not error and 0 <= drift <= tolerance_s
        return {'ok': ok, 'before': before, 'written': plan_set(when, digits), 'after': after,
                'clock_error': error, 'drift_s': drift, 'release': release}


def _release_hold(session):
    try:
        if getattr(session, 'sync_uncertain', False):
            session.resynchronize()
        session.force_special(8015, False)
        if special_bit(session, 8015):
            raise ClockError('M8015 remains ON')
    except BaseException as exc:
        exc.release = {'state': 'unknown', 'error': repr(exc)}
        raise
    return {'state': 'released'}
