"""Match teaching slots with BMP organizer bookings and check the room calendar for conflicts."""

import datetime as dtm
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

from src.room_booking.modules.bookings.categories import sanitize_exchange_category

MSK = ZoneInfo("Europe/Moscow")
_AUTO_TITLE_PREFIXES = ("Schedule Assistant IU Auto:", "Auto:")
_BOOKING_TITLE_FORWARD_PREFIXES = ("FW:", "RE:", "Fwd:")
_ORGANIZER_PREFIX = re.compile(r"^Schedule Assistant IU (?:Auto:\s*)?", re.IGNORECASE)
_SLOT_TITLE_RE = re.compile(r"^(.+?) \((\w+)(?:,\s*(.+))?\)$")
_WEEKDAYS = {
    name.lower(): index
    for index, name in enumerate(("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"))
}

type Occurrence = tuple[dtm.datetime, dtm.datetime]
type Conflict = tuple[dtm.datetime, dtm.datetime, list[dict[str, Any]]]


def parse_booking_datetime(value: str) -> dtm.datetime:
    parsed = dtm.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=MSK)
    return parsed.astimezone(MSK)


def auto_recurrence_fields(recurrence: Any) -> dict[str, Any] | None:
    """Read bounded weekly recurrence, including its interval, without assuming other patterns."""
    if isinstance(recurrence, dict):
        if recurrence.get("weekday") not in _WEEKDAYS:
            return None
        return dict(recurrence)
    if not isinstance(recurrence, str) or not recurrence.strip():
        return None
    try:
        root = ElementTree.fromstring(
            f'<root xmlns:t="http://schemas.microsoft.com/exchange/services/2006/types">{recurrence}</root>'
        )
    except ElementTree.ParseError, DefusedXmlException:
        return None
    values = {node.tag.rsplit("}", 1)[-1]: (node.text or "").strip() for node in root.iter()}
    weekday = values.get("DaysOfWeek", "").lower()
    if (
        "WeeklyRecurrence" not in values
        or weekday not in _WEEKDAYS
        or not values.get("StartDate")
        or not values.get("EndDate")
    ):
        return None
    try:
        interval = int(values.get("Interval") or 1)
    except ValueError:
        return None
    if interval < 1:
        return None
    return {
        "weekday": weekday,
        "start_date": values["StartDate"][:10],
        "until_date": values["EndDate"][:10],
        "interval": interval,
    }


def _strip_forwarding_title_prefix(title: str) -> str:
    text = title.strip()
    while True:
        stripped = False
        for prefix in _BOOKING_TITLE_FORWARD_PREFIXES:
            if text.casefold().startswith(prefix.casefold()):
                text = text[len(prefix) :].strip()
                stripped = True
                break
        if not stripped:
            return text


def strip_auto_booking_title_prefix(title: str) -> str:
    text = _strip_forwarding_title_prefix(title)
    for prefix in _AUTO_TITLE_PREFIXES:
        if text.casefold().startswith(prefix.casefold()):
            return text[len(prefix) :].strip()
    return text


def is_schedule_assistant_auto_title(title: str) -> bool:
    text = _strip_forwarding_title_prefix(title)
    return any(text.casefold().startswith(prefix.casefold()) for prefix in _AUTO_TITLE_PREFIXES)


def _normalized_title(title: str) -> str:
    return _ORGANIZER_PREFIX.sub("", strip_auto_booking_title_prefix(title), count=1).strip()


def _component_from_title(title: str) -> tuple[str, str | None] | None:
    if match := _SLOT_TITLE_RE.fullmatch(title):
        _, tag, audience = match.groups()
        return tag, audience.strip() if audience else None
    return None


def _categories(categories: list[Any]) -> tuple[str, ...]:
    return tuple(str(category) for category in categories if category != "Auto")


def _exchange_categories(categories: list[Any]) -> tuple[str, ...]:
    return _categories([text for category in categories if (text := sanitize_exchange_category(str(category)))])


def _course_names_match_for_auto(payload_course: str, booking_course: str) -> bool:
    if payload_course == booking_course:
        return True
    for separator in (":", " -", " —"):
        if booking_course.startswith(f"{payload_course}{separator}"):
            return True
        if payload_course.startswith(f"{booking_course}{separator}"):
            return True
    return False


def _program_codes_match_for_auto(payload_program: str, booking_program: str) -> bool:
    if payload_program == booking_program:
        return True
    return payload_program.split("/", 1)[0] == booking_program.split("/", 1)[0]


def _auto_booking_categories_match(payload_key: tuple[str, ...], auto_key: tuple[str, ...]) -> bool:
    if payload_key == auto_key:
        return True
    if len(payload_key) < 3 or len(auto_key) < 3:
        return False
    if payload_key[0] != auto_key[0]:
        return False
    if not _program_codes_match_for_auto(payload_key[1], auto_key[1]):
        return False
    return _course_names_match_for_auto(payload_key[-1], auto_key[-1])


def _matches_slot(payload: dict[str, Any], booking: dict[str, Any]) -> bool:
    """Only called for BMP candidates in the same room; room copies need stable identity."""
    if any(
        parse_booking_datetime(str(payload[key])).time() != parse_booking_datetime(str(booking[key])).time()
        for key in ("start", "end")
    ):
        return False
    if same_booking_identity(booking, payload):
        return True
    expected_title = _normalized_title(str(payload.get("title") or ""))
    actual_title = _normalized_title(str(booking.get("title") or ""))
    exact_title = bool(expected_title and expected_title == actual_title)
    expected_categories = payload.get("categories") or []
    actual_categories = booking.get("categories") or []
    expected_key = _categories(expected_categories)
    actual_key = _categories(actual_categories)
    if not expected_key or not actual_key:
        return exact_title

    expected_component = _component_from_title(expected_title)
    actual_component = _component_from_title(actual_title)
    if expected_component and actual_component and expected_component != actual_component:
        return False
    return _auto_booking_categories_match(expected_key, actual_key) or (
        exact_title and _exchange_categories(expected_categories) == _exchange_categories(actual_categories)
    )


def same_booking_identity(booking: dict[str, Any], reference: dict[str, Any]) -> bool:
    """Mailbox-scoped IDs or a shared UID prove identity; titles/time never do."""
    mailbox = booking.get("organizer_mailbox")
    reference_mailbox = reference.get("organizer_mailbox")
    if mailbox and reference_mailbox and str(mailbox).casefold() != str(reference_mailbox).casefold():
        return False
    for key in ("operation_id", "uid"):
        if booking.get(key) and booking.get(key) == reference.get(key):
            return True
    return bool(
        mailbox
        and reference_mailbox
        and booking.get("outlook_booking_id")
        and booking.get("outlook_booking_id") == reference.get("outlook_booking_id")
    )


def extra_booking_candidate_key(booking: dict[str, Any]) -> str | None:
    outlook_booking_id = booking.get("outlook_booking_id")
    if not outlook_booking_id:
        return None
    mailbox = str(booking.get("organizer_mailbox") or "").casefold()
    return f"id:{mailbox}:{outlook_booking_id}" if mailbox else f"id:{outlook_booking_id}"


def _first_date(recurrence: dict[str, Any]) -> dtm.date:
    start = dtm.date.fromisoformat(str(recurrence["start_date"]))
    weekday = _WEEKDAYS[str(recurrence["weekday"]).strip().lower()]
    return start + dtm.timedelta(days=(weekday - start.weekday()) % 7)


def _same_cadence(requested: dict[str, Any], actual: dict[str, Any]) -> bool:
    interval = int(requested.get("interval", 1))
    return (
        interval == int(actual.get("interval", 1))
        and requested["weekday"] == actual["weekday"]
        and (_first_date(requested) - _first_date(actual)).days % (7 * interval) == 0
    )


def iter_payload_occurrences(payload: dict[str, Any]) -> list[Occurrence]:
    recurrence = payload.get("recurrence")
    if isinstance(recurrence, dict):
        range_end = dtm.date.fromisoformat(str(recurrence["until_date"]))
        start_time = parse_booking_datetime(str(payload["start"])).time()
        end_time = parse_booking_datetime(str(payload["end"])).time()
        occurrences: list[Occurrence] = []
        interval = int(recurrence.get("interval", 1))
        if interval < 1:
            raise ValueError("Weekly recurrence interval must be positive")
        current = _first_date(recurrence)
        deleted = {str(value)[:10] for value in payload.get("deleted_occurrences", [])}
        while current <= range_end:
            if current.isoformat() not in deleted:
                start = dtm.datetime.combine(current, start_time).replace(tzinfo=MSK)
                end = dtm.datetime.combine(current, end_time).replace(tzinfo=MSK)
                occurrences.append((start, end))
            current += dtm.timedelta(weeks=interval)
        for modified in payload.get("modified_occurrences", []):
            original = parse_booking_datetime(str(modified["original_start"]))
            occurrences = [(start, end) for start, end in occurrences if start != original]
            occurrences.append(
                (parse_booking_datetime(str(modified["start"])), parse_booking_datetime(str(modified["end"])))
            )
        return sorted(occurrences)

    start = parse_booking_datetime(str(payload["start"]))
    end = parse_booking_datetime(str(payload["end"]))
    return [(start, end)]


def iter_booking_occurrences(booking: dict[str, Any]) -> list[Occurrence]:
    return _expand_booking(booking, auto_recurrence_fields(booking.get("recurrence")))


def _expand_booking(booking: dict[str, Any], recurrence: dict[str, Any] | None) -> list[Occurrence]:
    if booking.get("recurrence") and recurrence is None:
        return []
    return iter_payload_occurrences({**booking, "recurrence": recurrence})


@dataclass(eq=False)
class _CalendarBooking:
    data: dict[str, Any]
    occurrences: set[Occurrence]
    recurrence: dict[str, Any] | None
    complete: bool

    @classmethod
    def read(cls, data: dict[str, Any]) -> _CalendarBooking:
        recurrence = auto_recurrence_fields(data.get("recurrence"))
        occurrences = set(_expand_booking(data, recurrence))
        complete = bool(occurrences) and data.get("recurrence_complete", not bool(data.get("recurrence")))
        return cls(data, occurrences, recurrence, complete)


@dataclass
class BookingCoverage:
    expected: set[Occurrence]
    covered: set[Occurrence] = field(default_factory=set)
    matches: list[_CalendarBooking] = field(default_factory=list)
    uncertain: bool = False

    @property
    def bookings(self) -> list[dict[str, Any]]:
        return [booking.data for booking in self.matches]

    @property
    def missing(self) -> set[Occurrence]:
        return self.expected - self.covered

    @property
    def complete(self) -> bool:
        return bool(self.expected) and not self.missing and not self.uncertain


def _by_room(bookings: Iterable[dict[str, Any]]) -> dict[str, list[_CalendarBooking]]:
    rooms: dict[str, list[_CalendarBooking]] = defaultdict(list)
    for booking in bookings:
        if room_id := booking.get("room_id"):
            rooms[str(room_id)].append(_CalendarBooking.read(booking))
    return rooms


def _free_busy_copies(
    organizers: list[_CalendarBooking], room: list[_CalendarBooking]
) -> dict[_CalendarBooking, _CalendarBooking]:
    """Pair a single FreeBusy hold with a single BMP occurrence in this room.

    Exchange omits the UID from FreeBusy. This pairing only discounts a conflict;
    it never establishes coverage or grants permission to change a booking.
    """
    by_time: dict[Occurrence, list[_CalendarBooking]] = defaultdict(list)
    for own in organizers:
        for occurrence in own.occurrences:
            by_time[occurrence].append(own)

    holds: dict[Occurrence, list[_CalendarBooking]] = defaultdict(list)
    for entry in room:
        if str(entry.data.get("busy_type") or "").casefold() == "free":
            continue
        for occurrence in entry.occurrences & by_time.keys():
            holds[occurrence].append(entry)

    copies = {}
    for occurrence, entries in holds.items():
        if len(entries) != 1 or len(by_time[occurrence]) != 1:
            continue
        entry = entries[0]
        data = entry.data
        if data.get("source") != "free_busy" or data.get("recurrence"):
            continue
        if any(data.get(key) for key in ("uid", "operation_id", "outlook_booking_id", "organizer_mailbox")):
            continue
        own = by_time[occurrence][0]
        if not own.complete or own.data.get("room_response") not in {"Accept", "Tentative"}:
            continue
        title = str(data.get("title") or "").strip()
        if title.startswith(_AUTO_TITLE_PREFIXES) and title == own.data.get("title"):
            copies[entry] = own
    return copies


class BookingMatcher:
    def __init__(self, auto_bookings: Iterable[dict[str, Any]], room_bookings: Iterable[dict[str, Any]] = ()) -> None:
        self._auto = _by_room(auto_bookings)
        self._room = _by_room(room_bookings)
        self._free_busy_copies = {
            entry: own
            for room_id, entries in self._room.items()
            for entry, own in _free_busy_copies(self._auto.get(room_id, []), entries).items()
        }

    def coverage(self, payload: dict[str, Any]) -> BookingCoverage:
        result = BookingCoverage(expected=set(iter_payload_occurrences(payload)))
        requested = payload.get("recurrence")
        room_id = str(payload.get("room_id"))
        for booking in self._auto.get(room_id, []):
            if not _matches_slot(payload, booking.data):
                continue
            matching = result.expected & booking.occurrences
            if not matching and booking.occurrences:
                continue
            result.matches.append(booking)
            result.uncertain |= not booking.complete or bool(
                requested and booking.recurrence and not _same_cadence(requested, booking.recurrence)
            )
            if booking.complete:
                result.covered.update(matching)
        return result

    def conflicts(
        self, payload: dict[str, Any], coverage: BookingCoverage, *, after: dtm.datetime | None = None
    ) -> list[Conflict]:
        candidates = []
        for booking in self._room.get(str(payload.get("room_id")), []):
            if str(booking.data.get("busy_type") or "").casefold() == "free":
                continue
            own_occurrences = {
                occurrence
                for own in coverage.matches
                if same_booking_identity(booking.data, own.data) or self._free_busy_copies.get(booking) is own
                for occurrence in coverage.expected & own.occurrences
            }
            if same_booking_identity(booking.data, payload):
                own_occurrences.update(coverage.expected)
            remaining = booking.occurrences - own_occurrences
            if remaining:
                candidates.append((booking.data, remaining))
        conflicts = []
        for start, end in sorted(coverage.expected):
            check_start = max(start, after) if after is not None else start
            if check_start >= end:
                continue
            hits = [
                booking
                for booking, times in candidates
                if any(check_start < busy_end and busy_start < end for busy_start, busy_end in times)
            ]
            if hits:
                conflicts.append((start, end, hits))
        return conflicts

    def extra_bookings(self, coverages: Iterable[BookingCoverage]) -> list[tuple[str, dict[str, Any], bool]]:
        """Return extra BMP bookings and whether a whole-booking cancellation is safe.

        Only the organizer listing supplies managed bookings. A room-calendar or FreeBusy entry
        can block a slot, but its title is not proof that we own an extra booking.
        """
        retained: dict[_CalendarBooking, set[Occurrence]] = defaultdict(set)
        for coverage in coverages:
            for booking in coverage.matches:
                retained[booking].update(coverage.expected & booking.occurrences)

        extras = []
        seen: set[str] = set()
        for bookings in self._auto.values():
            for booking in bookings:
                key = extra_booking_candidate_key(booking.data)
                if key is None or key in seen:
                    continue
                seen.add(key)
                teaching_dates = retained.get(booking, set())
                if booking.occurrences and booking.occurrences <= teaching_dates:
                    continue
                can_cancel = bool(booking.data.get("can_cancel") and booking.complete and not teaching_dates)
                extras.append((key, booking.data, can_cancel))
        return sorted(extras, key=lambda extra: parse_booking_datetime(str(extra[1]["start"])))
