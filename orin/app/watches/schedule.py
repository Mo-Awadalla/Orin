import re
from datetime import datetime, time, timedelta, timezone
from typing import Literal, TypedDict
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class OnChange(TypedDict):
    kind: Literal["on_change"]


class Weekly(TypedDict):
    kind: Literal["weekly"]
    weekday: int
    time: str
    timezone: str


Trigger = OnChange | Weekly
ON_CHANGE_INTERVAL = timedelta(seconds=5)
FAILURE_DELAY = timedelta(minutes=1)


def parse_trigger(value: object) -> Trigger:
    if isinstance(value, dict):
        if value == {"kind": "on_change"}:
            return {"kind": "on_change"}
        if set(value) == {"kind", "weekday", "time", "timezone"} and value["kind"] == "weekly":
            weekday, clock, zone = value["weekday"], value["time"], value["timezone"]
            if (
                type(weekday) is int and 0 <= weekday <= 6
                and isinstance(clock, str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock)
                and isinstance(zone, str) and len(zone) <= 128 and "\x00" not in zone
            ):
                try:
                    ZoneInfo(zone)
                except (ZoneInfoNotFoundError, ValueError, UnicodeError):
                    pass
                else:
                    return {"kind": "weekly", "weekday": weekday, "time": clock, "timezone": zone}
    raise ValueError("Invalid trigger. Use on_change or a weekly weekday, HH:MM time and IANA timezone.")


def next_due(trigger: Trigger, now: datetime, *, first: bool = False) -> datetime:
    if trigger["kind"] == "on_change":
        return now if first else now + ON_CHANGE_INTERVAL

    zone = ZoneInfo(trigger["timezone"])
    local_date = now.astimezone(zone).date()
    day = local_date + timedelta(days=(trigger["weekday"] - local_date.weekday()) % 7)
    clock = time.fromisoformat(trigger["time"])
    while True:
        wall = datetime.combine(day, clock, tzinfo=zone)
        due = wall.astimezone(timezone.utc)
        if due > now and due.astimezone(zone).replace(tzinfo=None) == wall.replace(tzinfo=None):
            return due
        day += timedelta(days=7)
