"""When an outlet / mobile van can fit tyres: the dates and time slots it offers.

From its Store Locator settings (storelocator table, admin form):
  opening_hours_one / _two  free text, e.g. "Mon-Sat: 08:00 AM - 10:00 PM", "Sun: 11:00 AM – 07:00 PM",
                            "Fri: Closed", or just "09:00 - 13:00" (every day). Days not mentioned are closed
                            once any line names a day. No hours at all (or none that can be read) = open all day.
  skip_days                 days to skip from today (0 = today can be booked)
  cutoff_time               "HH:MM": after this (UAE time) today can't be booked; only when skip_days = 0
  skip_hours                "2 Hours": today's slots must start at least this long from now; only when skip_days = 0

Blocked pickup dates (Klever Settings > Auto Installer Sync, e.g. public holidays) are closed for every outlet and van.

A slot is offered when it fits wholly inside an opening interval of that day. Used by the store-locator API
(the Preferred Date / Time dropdowns, static/js/cart.js) and again by services/orders.py when the order is
placed, so the two always agree.
"""
import logging
import re
from datetime import date, datetime, timedelta, timezone

log = logging.getLogger(__name__)

UAE_TZ = timezone(timedelta(hours=4))
TIME_SLOTS = ['09:00 AM - 11:00 AM', '11:00 AM - 01:00 PM', '02:00 PM - 04:00 PM',
              '04:00 PM - 06:00 PM', '06:00 PM - 08:00 PM']
DAYS_SHOWN = 30          # dates offered in the dropdown
DAYS_AHEAD_MAX = 60      # latest date an order may still carry (a date picked earlier)

_DAY = {'mon': 0, 'tue': 1, 'wed': 2, 'thu': 3, 'fri': 4, 'sat': 5, 'sun': 6}
_DASH = r'\s*(?:-|–|—|to)\s*'
_TIME = re.compile(r'(\d{1,2})(?:[:.](\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?', re.I)


def _minutes(text):
    """'08:00 AM' / '8 pm' / '20:00' / '8:30pm' -> minutes after midnight, or None."""
    m = _TIME.fullmatch(str(text or '').strip())
    if not m:
        return None
    h, mins, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or '').lower().replace('.', '')
    if ap == 'pm' and h < 12:
        h += 12
    elif ap == 'am' and h == 12:
        h = 0
    if h > 24 or mins > 59:
        return None
    return h * 60 + mins


def _slot_range(slot):
    start, end = re.split(_DASH, slot, maxsplit=1)
    return _minutes(start), _minutes(end)


def _days(label):
    """'Mon-Sat' / 'Sun' / 'Mon, Wed & Fri' / 'Daily' / 'Weekdays' -> set of weekday numbers (Mon=0), or None."""
    text = (label or '').strip().lower()
    if not text or re.search(r'daily|every\s*day|all\s*days|7\s*days|open', text):
        return set(range(7))
    if 'weekday' in text:
        return set(range(5))
    if 'weekend' in text:
        return {5, 6}
    out = set()
    for part in re.split(r'\s*(?:,|&|/|\band\b)\s*', text):
        ends = [p[:3] for p in re.split(_DASH, part) if p.strip()]
        if not ends or any(e not in _DAY for e in ends):
            return None   # not a day list we can read
        a, b = _DAY[ends[0]], _DAY[ends[-1]]
        out.update(range(a, b + 1) if a <= b else list(range(a, 7)) + list(range(0, b + 1)))
    return out or None


def weekly_hours(*texts):
    """Opening-hours lines -> {weekday: [(open_min, close_min), ...]}, or None when there is nothing to go by."""
    week, any_line = {d: [] for d in range(7)}, False
    for text in texts:
        text = (text or '').strip()
        if not text:
            continue
        label, sep, hours = text.partition(': ')
        if not sep:
            label, hours = '', text
        days = _days(label)
        if days is None:
            continue
        if re.search(r'closed|off|holiday', hours, re.I):
            any_line = True          # those days stay closed
            continue
        times = re.split(_DASH, hours.strip(), maxsplit=1)
        if len(times) != 2:
            continue
        start, end = _minutes(times[0]), _minutes(times[1])
        if start is None or end is None:
            continue
        if end <= start:
            end = 24 * 60            # open past midnight
        any_line = True
        for d in days:
            week[d].append((start, end))
    return week if any_line else None


_WEEKDAY = {'monday': 0, 'tuesday': 1, 'wednesday': 2, 'thursday': 3, 'friday': 4, 'saturday': 5, 'sunday': 6}


def schedule_hours(schedule):
    """A centre synced from Tyrescart (services/installer_sync.py): schedule_json {"sunday": [{"start": "09:00",
    "end": "18:00"}], ...} -> {weekday: [(open_min, close_min), ...]}; a day left out or with no slots is closed.
    None when there is no schedule."""
    if isinstance(schedule, str):
        try:
            import json
            schedule = json.loads(schedule)
        except ValueError:
            return None
    if not isinstance(schedule, dict) or not schedule:
        return None
    week = {d: [] for d in range(7)}
    for name, slots in schedule.items():
        day = _WEEKDAY.get(str(name).strip().lower())
        if day is None:
            continue
        for slot in slots or []:
            start, end = _minutes((slot or {}).get('start')), _minutes((slot or {}).get('end'))
            if start is not None and end is not None:
                week[day].append((start, 24 * 60 if end <= start else end))
    # Tyrescart lists back-to-back slots (11:00-14:00, 14:00-17:00): one opening period, so a slot of ours
    # that crosses 14:00 still fits
    for day, spans in week.items():
        merged = []
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        week[day] = merged
    return week


def _int(value, default=0):
    m = re.search(r'\d+', str(value or ''))
    return int(m.group()) if m else default


BLOCKED_KEY = 'blocked_pickup_dates'      # settings table: [{"date": "YYYY-MM-DD", "note": "New Year"}, ...]
MAX_BLOCKED, MAX_NOTE = 200, 100


def clean_blocked_dates(rows):
    """The admin's rows as [{"date", "note"}], sorted, or ValueError. Rows left completely empty are dropped."""
    if not isinstance(rows, list):
        raise ValueError('Blocked Pickup Dates: send a list of dates.')
    out = {}
    for r in rows:
        r = r if isinstance(r, dict) else {}
        raw, note = str(r.get('date') or '').strip(), ' '.join(str(r.get('note') or '').split())[:MAX_NOTE]
        if not raw and not note:
            continue
        try:
            day = datetime.strptime(raw, '%Y-%m-%d').date().isoformat()
        except ValueError:
            raise ValueError(f'Blocked Pickup Dates: choose a date for "{note}".' if not raw
                             else f'Blocked Pickup Dates: "{raw}" is not a valid date.')
        if day in out:
            raise ValueError(f'Blocked Pickup Dates: {date.fromisoformat(day):%d %b %Y} is in the list twice.')
        out[day] = {'date': day, 'note': note}
    if len(out) > MAX_BLOCKED:
        raise ValueError(f'Blocked Pickup Dates: up to {MAX_BLOCKED} dates.')
    return [out[d] for d in sorted(out)]


def get_blocked_dates():
    from models.setting import Setting
    rows = Setting.get(BLOCKED_KEY, [])
    return rows if isinstance(rows, list) else []


def save_blocked_dates(clean):
    from models.setting import Setting
    Setting.set(BLOCKED_KEY, clean, group='installer_sync')


def blocked_days():
    """{'YYYY-MM-DD', ...}: days no outlet or van can be booked."""
    try:
        return {r['date'] for r in get_blocked_dates() if isinstance(r, dict) and r.get('date')}
    except Exception:
        log.exception('blocked pickup dates could not be read')
        return set()


def slots_for(row, day, now=None, blocked=None):
    """The TIME_SLOTS this outlet / van offers on `day` (a date), given its storelocator row.
    blocked: blocked_days(), when the caller already has it."""
    if day.isoformat() in (blocked_days() if blocked is None else blocked):
        return []
    now = now or datetime.now(UAE_TZ)
    today = now.date()
    skip_days = min(max(_int(row.get('skip_days')), 0), DAYS_AHEAD_MAX)
    if day < today + timedelta(days=skip_days) or day > today + timedelta(days=DAYS_AHEAD_MAX):
        return []
    # synced from Tyrescart: its per-day slots; else the admin form's opening-hours lines
    week = schedule_hours(row.get('schedule_json')) if row.get('tyrescart_id') else None
    if week is None:
        week = weekly_hours(row.get('opening_hours_one'), row.get('opening_hours_two'))
    intervals = [(0, 24 * 60)] if week is None else week[day.weekday()]
    slots = [s for s in TIME_SLOTS
             if any(o <= _slot_range(s)[0] and _slot_range(s)[1] <= c for o, c in intervals)]
    if day == today:
        now_min = now.hour * 60 + now.minute
        cutoff = _minutes(row.get('cutoff_time'))
        if cutoff is not None and now_min >= cutoff:
            return []
        lead = _int(row.get('skip_hours')) * 60
        slots = [s for s in slots if _slot_range(s)[0] >= now_min + lead]
    return slots


def availability(row, now=None, days=DAYS_SHOWN, blocked=None):
    """[[ 'YYYY-MM-DD', [slot index, ...] ], ...] for the next `days` days that have at least one slot."""
    now = now or datetime.now(UAE_TZ)
    blocked = blocked_days() if blocked is None else blocked
    out = []
    for i in range(days + 1):
        day = now.date() + timedelta(days=i)
        slots = slots_for(row, day, now, blocked)
        if slots:
            out.append([day.isoformat(), [TIME_SLOTS.index(s) for s in slots]])
    return out
