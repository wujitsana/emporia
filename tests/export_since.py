"""A `since` for `GET /games/export` that reads a page of its own, so the relay's cache of the public export is not
reused between tests: a real ISO time (the relay refuses any other `since`), within January 1999 (before every game),
unique to the microsecond."""
import uuid
from datetime import UTC, datetime, timedelta


def unique_since() -> str:
    return (datetime(1999, 1, 1, tzinfo=UTC) + timedelta(microseconds=uuid.uuid4().int % 10**12)).isoformat()
