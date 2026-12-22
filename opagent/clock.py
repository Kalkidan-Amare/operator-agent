"""Time as the business sees it. In a simulated week the adapter moves it; nothing else reads the wall clock."""
from datetime import datetime, timedelta, timezone


def parse(at: str) -> datetime:
    d = datetime.fromisoformat(at.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plus(at: str, **delta) -> str:
    return iso(parse(at) + timedelta(**delta))


def days_between(a: str, b: str) -> float:
    return (parse(b) - parse(a)).total_seconds() / 86400


class Clock:
    """Virtual when `at` is given, else real UTC. It never goes back: late events do not rewind the business."""

    def __init__(self, at: str | None = None):
        self._at = parse(at) if at else None

    def now(self) -> str:
        return iso(self._at or datetime.now(timezone.utc))

    def move_to(self, at: str) -> None:
        self._at = max(parse(at), self._at) if self._at else parse(at)
