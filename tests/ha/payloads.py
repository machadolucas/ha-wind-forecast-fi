"""Replies as the two sources send them, for any start time and length."""

from __future__ import annotations

from datetime import datetime, timedelta


def fingrid_payload(start: datetime, hours: int = 72, value: float = 900.0) -> dict:
    """What Fingrid sends: quarter-hours over ``hours``, newest first."""
    quarter = timedelta(minutes=15)
    rows = [
        {
            "startTime": (start + i * quarter).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "endTime": (start + (i + 1) * quarter).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "value": value,
        }
        for i in range(hours * 4)
    ]
    return {"data": rows[::-1]}


def fmi_payload(start: datetime, hours: int = 60) -> dict:
    """What FMI sends: one start time per hour, in milliseconds, with GW."""
    first = int(start.timestamp() * 1000)
    return {"series": [{"data": [[first + h * 3_600_000, 1.5] for h in range(hours)]}]}
