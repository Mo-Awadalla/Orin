import re
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import NotRequired, TypedDict
from unicodedata import normalize
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from icalendar import vDatetime
from icalendar.parser import Contentlines, Parameters, q_split, unescape_backslash
from itsdangerous import BadData, URLSafeTimedSerializer

from .schedule import Meeting

MAX_CALENDAR_BYTES = 64 * 1024
_EVENT_PROPERTIES = {"DTSTART", "RRULE", "STATUS", "SUMMARY", "UID"}
_RECURRENCE_EXCEPTIONS = {"RDATE", "EXRULE", "EXDATE", "RECURRENCE-ID"}
_INVALID_CALENDAR = "Choose a valid .ics file containing one meeting."
_TIMEZONE_HELP = "Use UTC or an IANA timezone without an embedded definition. Try exporting the event in UTC."


class CalendarEvent(TypedDict):
    uid_sha256: str
    title: str
    starts_at: str
    occurrence_starts_at: NotRequired[list[str]]
    schedule_fingerprint: NotRequired[str]


class InvalidMeetingDraft(ValueError):
    pass


def _calendar_properties(raw: bytes) -> tuple[dict[str, tuple[Parameters, str]], set[str]]:
    properties: dict[str, tuple[Parameters, str]] = {}
    embedded_zones: set[str] = set()
    stack: list[str] = []
    seen_calendar = seen_event = False
    # Decode after unfolding so a producer's fold cannot split a UTF-8 character.
    unfolded = re.sub(rb"\r?\n[ \t]", b"", raw)
    try:
        if b"\x00" in unfolded:
            raise ValueError
        lines = Contentlines.from_ical(unfolded.decode("utf-8-sig"))
    except ValueError:
        raise ValueError(_INVALID_CALENDAR) from None

    # Parsing full components would evaluate and cache uploaded VTIMEZONE rules.
    for line in lines:
        if not line:
            continue
        try:
            name, params, value = line.raw_parts()
        except ValueError:
            raise ValueError(_INVALID_CALENDAR) from None
        name = name.upper()
        if name == "BEGIN":
            component = value.upper()
            if params or not re.fullmatch(r"[A-Z0-9-]+", component):
                raise ValueError(_INVALID_CALENDAR)
            if not stack:
                if seen_calendar or component != "VCALENDAR":
                    raise ValueError(_INVALID_CALENDAR)
                seen_calendar = True
            elif component == "VCALENDAR":
                raise ValueError(_INVALID_CALENDAR)
            if component in {"VEVENT", "VTIMEZONE"} and stack != ["VCALENDAR"]:
                raise ValueError(_INVALID_CALENDAR)
            if component == "VEVENT":
                if seen_event:
                    raise ValueError(_INVALID_CALENDAR)
                seen_event = True
            stack.append(component)
        elif name == "END":
            if params or not stack or stack.pop() != value.upper():
                raise ValueError(_INVALID_CALENDAR)
        elif not stack:
            raise ValueError(_INVALID_CALENDAR)
        elif stack == ["VCALENDAR", "VTIMEZONE"] and name == "TZID":
            embedded_zones.add(unescape_backslash(value))
        elif stack == ["VCALENDAR", "VEVENT"] and name in _RECURRENCE_EXCEPTIONS:
            raise ValueError("Recurrence exceptions and occurrence overrides are not supported.")
        elif (stack == ["VCALENDAR", "VEVENT"] and name in _EVENT_PROPERTIES) or (
            stack == ["VCALENDAR"] and name == "METHOD"
        ):
            if name in properties or len(params) != len(q_split(line[:line.value_separator_index()], ";")) - 1:
                raise ValueError(_INVALID_CALENDAR)
            properties[name] = params, value

    if stack or not seen_event or not {"UID", "DTSTART"} <= properties.keys():
        raise ValueError(_INVALID_CALENDAR)
    return properties, embedded_zones


def _local_start(params: Parameters, value: str, embedded_zones: set[str]) -> datetime:
    value_type = params.get("VALUE", "DATE-TIME")
    if not isinstance(value_type, str) or value_type.upper() != "DATE-TIME" or not re.fullmatch(
        r"[0-9]{8}T[0-9]{6}Z?", value.upper(),
    ):
        raise ValueError("The meeting must have a valid date and time. All-day events are not supported.")
    try:
        start = vDatetime.from_ical(value.upper())
    except ValueError:
        raise ValueError("The meeting must have a valid date and time.") from None
    if start.tzinfo is not None:
        if "TZID" in params:
            raise ValueError(_TIMEZONE_HELP)
        return start.astimezone(timezone.utc)

    tzid = params.get("TZID")
    if (
        not isinstance(tzid, str) or len(tzid) > 128 or tzid in embedded_zones
        or tzid in {"Factory", "localtime", "posixrules"}
        or tzid.startswith(("posix/", "right/"))
    ):
        raise ValueError(_TIMEZONE_HELP)
    try:
        return start.replace(tzinfo=ZoneInfo(tzid))
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(_TIMEZONE_HELP) from None


def _start_in_utc(start: datetime) -> datetime:
    if start.tzinfo is timezone.utc:
        return start
    try:
        first = start.astimezone(timezone.utc)
        second = start.replace(fold=1).astimezone(timezone.utc)
        if first != second or first.astimezone(start.tzinfo) != start:
            raise ValueError("The meeting time is ambiguous or invalid in that timezone. Export the event in UTC.")
    except OverflowError:
        raise ValueError(_TIMEZONE_HELP) from None
    return first


def _weekly_count(params: Parameters, value: str) -> int:
    freq, _, count = value.upper().partition(";")
    if count == "FREQ=WEEKLY":
        freq, count = count, freq
    digits = re.fullmatch(r"COUNT=0*([0-9]{1,2})", count)
    if not params and freq == "FREQ=WEEKLY" and digits and 2 <= (number := int(digits[1])) <= 52:
        return number
    raise ValueError("Only weekly recurrence with a COUNT from 2 to 52 is supported.")


def parse_calendar_event(raw: bytes, now: datetime) -> CalendarEvent:
    properties, embedded_zones = _calendar_properties(raw)
    method = properties["METHOD"][1].upper() if "METHOD" in properties else None
    status = properties["STATUS"][1].upper() if "STATUS" in properties else None
    if method not in {None, "PUBLISH", "REQUEST"} or status not in {None, "CONFIRMED"}:
        raise ValueError("Export a confirmed event. Tentative meetings, cancellations and replies are not supported.")
    uid = normalize("NFC", unescape_backslash(properties["UID"][1]).strip())
    if not uid or not uid.isprintable():
        raise ValueError("The meeting must have a valid UID.")
    params, value = properties["DTSTART"]
    local_start = _local_start(params, value, embedded_zones)
    start = _start_in_utc(local_start)
    rule = properties.get("RRULE")
    if rule is None and start <= now:
        raise ValueError("The meeting must start in the future.")
    title = unescape_backslash(properties["SUMMARY"][1]) if "SUMMARY" in properties else ""
    event: CalendarEvent = {
        "uid_sha256": sha256(uid.encode("utf-8")).hexdigest(),
        "title": " ".join(title.split())[:200] or "Untitled meeting",
        "starts_at": start.isoformat(),
    }
    if rule is not None:
        all_starts = [event["starts_at"]]
        future_starts = all_starts.copy() if start > now else []
        for week in range(1, _weekly_count(*rule)):
            try:
                occurrence = _start_in_utc(local_start + timedelta(weeks=week))
            except OverflowError:
                raise ValueError("The meeting series contains an invalid date.") from None
            occurrence_iso = occurrence.isoformat()
            all_starts.append(occurrence_iso)
            if occurrence > now:
                future_starts.append(occurrence_iso)
        if not future_starts:
            raise ValueError("At least one occurrence must start in the future.")
        event["starts_at"] = future_starts[0]
        event["occurrence_starts_at"] = future_starts
        event["schedule_fingerprint"] = sha256("\n".join(all_starts).encode("ascii")).hexdigest()
    return event


def _serializer(secret: str | bytes) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(secret, salt="orin-meeting-draft")


def issue_event_token(event: CalendarEvent, *, owner: tuple[int, int], secret: str | bytes) -> str:
    return _serializer(secret).dumps({"user_id": owner[0], "tenant_id": owner[1], "event": event})


def decode_event_token(token: object, *, owner: tuple[int, int], secret: str | bytes) -> CalendarEvent:
    error = "This meeting preview is invalid or has expired. Import the .ics file again."
    if not isinstance(token, str) or not token:
        raise InvalidMeetingDraft(error)
    try:
        payload = _serializer(secret).loads(token, max_age=3600)
    except BadData:
        raise InvalidMeetingDraft(error) from None
    if (payload["user_id"], payload["tenant_id"]) != owner:
        raise InvalidMeetingDraft(error)
    return payload["event"]


def parse_meeting_trigger(value: dict, *, owner: tuple[int, int], secret: str | bytes) -> Meeting:
    if value.keys() != {"kind", "event_token", "lead_minutes"}:
        raise ValueError("Send the meeting event token and lead_minutes.")
    lead = value["lead_minutes"]
    if type(lead) is not int or not 1 <= lead <= 10080:
        raise ValueError("lead_minutes must be a whole number from 1 to 10080.")
    event = decode_event_token(value["event_token"], owner=owner, secret=secret)
    if "occurrence_starts_at" in event or "schedule_fingerprint" in event:
        raise ValueError("Confirm this meeting series through a matter enrollment.")
    return {
        "kind": "meeting",
        "uid_sha256": event["uid_sha256"],
        "title": event["title"],
        "starts_at": event["starts_at"],
        "lead_minutes": lead,
    }
