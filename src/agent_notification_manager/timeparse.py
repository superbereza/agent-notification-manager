"""Times as agents write them ↔ UTC epoch seconds."""
import os
import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
MAX_DURATION = 3660 * 86400
HOURS = re.compile(r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)")


def clean(text):
    """Text from outside, safe to store and to type into a terminal: no control characters, no broken unicode."""
    text = re.sub(r"\r\n?", "\n", str(text)).encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    return re.sub(r"[^\n\t\x20-\x7e\xa0-\U0010ffff]", "", text)


class TimeError(ValueError):
    pass


def system_zone():
    """IANA name of this machine's timezone; UTC when it can't be told."""
    for name in (os.environ.get("TZ", ""), os.path.realpath("/etc/localtime").partition("zoneinfo/")[2]):
        try:
            if name:
                ZoneInfo(name)
                return name
        except Exception:
            pass
    return "UTC"


def local(epoch, tz):
    return datetime.fromtimestamp(epoch, ZoneInfo(tz))


def parse_duration(text):
    if not re.fullmatch(r"(\d+[smhd])+", text or ""):
        raise TimeError(f"bad duration '{text}': use 30m, 2h, 1d or 1h30m")
    total = sum(int(n) * UNITS[u] for n, u in re.findall(r"(\d+)([smhd])", text))
    if not 0 < total <= MAX_DURATION:
        raise TimeError(f"bad duration '{text}': must be more than 0 and less than 10 years")
    return total


def next_clock(hour, minute, after, tz):
    """The first HH:MM strictly after the given moment."""
    day = local(after, tz).date()
    for shift in range(3):
        t = datetime.combine(day + timedelta(days=shift), time(hour, minute), ZoneInfo(tz)).timestamp()
        if t > after:
            return int(t)
    raise TimeError("no such time")


def parse_at(text, now, tz, after=None):
    """HH:MM = its next occurrence (after `after`, default now); or an ISO date with time."""
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", text or "")
    if m:
        return next_clock(int(m[1]), int(m[2]), now if after is None else after, tz)
    if not re.match(r"\d{4}-\d\d-\d\d[T ]\d", text or ""):
        raise TimeError(f"bad time '{text}': use HH:MM or 2030-01-31T18:00")
    try:
        t = datetime.fromisoformat(text)
        t = int((t if t.tzinfo else t.replace(tzinfo=ZoneInfo(tz))).timestamp())
    except (ValueError, OverflowError) as e:
        raise TimeError(f"bad time '{text}': {e}") from None
    if t <= now:
        raise TimeError(f"'{text}' is in the past ({fmt(t, tz)})")
    return t


def in_hours(hours, epoch, tz):
    """hours = 'HH:MM-HH:MM' (may cross midnight); '' = always."""
    if not hours:
        return True
    a, b = hours.split("-")
    t = local(epoch, tz).strftime("%H:%M")
    return a <= t < b if a < b else (t >= a or t < b)


def fmt(epoch, tz):
    return local(epoch, tz).strftime("%a %Y-%m-%d %H:%M ") + tz


def iso(epoch, tz):
    return local(epoch, tz).isoformat()


def utc_iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def span(seconds):
    m = max(0, int(seconds)) // 60
    d, h, m = m // 1440, m % 1440 // 60, m % 60
    return " ".join(f"{n}{u}" for n, u in ((d, "d"), (h, "h"), (m, "m")) if n) or "0m"
