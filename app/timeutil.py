"""Time helpers.

All timestamps in the database are naive UTC (that is what the existing
columns hold), so the app has exactly one place that produces them.
``datetime.utcnow()`` is deprecated from Python 3.12 onward.
"""
from __future__ import annotations

from datetime import datetime, timezone


def utcnow() -> datetime:
    """Current UTC time as a naive datetime, matching the DB columns."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso(dt: datetime | None, timespec: str = "seconds") -> str | None:
    return dt.isoformat(timespec=timespec) if dt else None
