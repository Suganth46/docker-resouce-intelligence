"""UTC timestamps for public response fields."""

from datetime import datetime, timezone
from typing import Annotated

from pydantic import PlainSerializer


def _as_utc(value: datetime) -> datetime:
    """Storage uses naive UTC. Preserve the instant for offset-aware input."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


UTCDateTime = Annotated[datetime, PlainSerializer(_as_utc, return_type=datetime, when_used="json")]
