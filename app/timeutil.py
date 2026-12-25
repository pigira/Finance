"""Clock helpers.

Convention: every datetime stored in the database is UTC *without* tzinfo
(SQLite has no time-zone-aware type). Conversion to the display time zone
happens only at the edge, in the templates.
"""

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

# The time every clock reading answers with, in the dividends demo. None: the real time.
_frozen_now: datetime | None = None


def freeze_today(day: date | None) -> None:
    """Stop the clock at noon (UTC) of that day, or start it again (None). For the setting
    DEMO_TODAY only; every entry point calls it with its settings."""
    global _frozen_now
    _frozen_now = None if day is None else datetime.combine(day, time(12))


def utc_now() -> datetime:
    """Current time as a naive UTC datetime (the storage convention)."""
    if _frozen_now is not None:
        return _frozen_now
    return datetime.now(UTC).replace(tzinfo=None)


def to_local(utc_naive: datetime, tz_name: str) -> datetime:
    """Convert a stored (naive UTC) datetime to an aware datetime in `tz_name`."""
    return utc_naive.replace(tzinfo=UTC).astimezone(ZoneInfo(tz_name))


def local_today(tz_name: str, now_utc: datetime | None = None) -> date:
    """Calendar date in the display time zone (decides which row is "today's")."""
    return to_local(now_utc or utc_now(), tz_name).date()
