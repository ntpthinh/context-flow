"""Time helpers — kept in the domain so entities use a single timestamp convention."""

from __future__ import annotations

from datetime import datetime, timezone


def iso_to_ms(value: str) -> int:
    """Convert an ISO-8601 timestamp (possibly ``Z``-suffixed) to epoch milliseconds."""
    if not value:
        return 0
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return 0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)
