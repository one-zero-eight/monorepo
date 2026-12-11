"""Plan edits to existing Outlook bookings without guessing which class they belong to."""

import datetime as dtm
import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, replace

from src.clients.room_booking import BmpExpectedPlacement, BmpUpdateRequest
from src.room_booking.modules.bookings.categories import sanitize_exchange_categories
from src.schedule_assistant.modules.bookings.client import BookingDTO, booking_as_dict
from src.schedule_assistant.modules.bookings.match import (
    MSK,
    BookingCoverage,
    Occurrence,
    auto_recurrence_fields,
    iter_booking_occurrences,
    strip_auto_booking_title_prefix,
)
from src.schedule_assistant.modules.bookings.schemas import BookingUpdate
from src.schedule_assistant.modules.issues.booking_slots import BookableSlot


def _key(title: str, categories: list[str] | None) -> tuple[str, tuple[str, ...]]:
    return strip_auto_booking_title_prefix(title), tuple(
        category for category in sanitize_exchange_categories(categories) or [] if category != "Auto"
    )


def _email_set(emails: list[str]) -> set[str]:
    return {email.strip().casefold() for email in emails if email.strip()}


def _request_fingerprint(request: BmpUpdateRequest) -> str:
    data = request.model_dump(mode="json")
    for participants in (data, data["expected"]):
        if participants.get("participant_emails") is not None:
            participants["participant_emails"] = sorted(_email_set(participants["participant_emails"]))
    return json.dumps(data, sort_keys=True)


def _describe(room: str, times: set[Occurrence]) -> str:
    first, end = min(times)
    last, _ = max(times)
    dates = f"{first:%d.%m.%Y}"
    if len(times) > 1:
        dates += f"–{last:%d.%m.%Y} (занятий: {len(times)})"
    return f"{dates}, {first:%H:%M}–{end:%H:%M} · {room}"


@dataclass(frozen=True)
class _Source:
    booking: BookingDTO
    times: set[Occurrence]
    anchor: dtm.datetime | None = None

    @property
    def booking_id(self) -> str:
        return self.booking.series_booking_id or str(self.booking.outlook_booking_id)

    @property
    def identity(self) -> tuple[str, dtm.datetime | None]:
        return self.booking_id, self.anchor


@dataclass(frozen=True)
class UpdatePlan:
    review: BookingUpdate
    request: BmpUpdateRequest
    source: BookingDTO
    added_times: set[Occurrence]
    "New occupancies to check for conflicts"
    old_times: set[Occurrence]
    times: set[Occurrence]
    "Occurrences of the booking after the update"


def _as_plan(slot: BookableSlot, expected: set[Occurrence], source: _Source) -> UpdatePlan:
    booking = source.booking
    start, end = min(source.times)
    old_room = str(booking.room_id)
    room = str(slot.payload["room_id"])
    participants: list[str] | None = slot.payload.get("participant_emails", [])
    if source.anchor is None and _has_exceptions(booking):
        # Shorten first; invitation changes are offered on the surviving occurrences on the next review.
        expected = source.times & expected
        added: set[Occurrence] = set()
        participants = None
    else:
        added = expected - source.times if room == old_room else expected
    request = BmpUpdateRequest.model_validate(
        {
            "booking_id": source.booking_id,
            "occurrence_start": source.anchor,
            "expected": BmpExpectedPlacement(
                room_id=old_room,
                start=booking.start_time if source.anchor is None else start,
                end=booking.end_time if source.anchor is None else end,
                recurrence=booking.recurrence if source.anchor is None else None,
                participant_emails=booking.participant_emails if participants is not None else None,
            ),
            "room_id": room,
            "start": slot.payload["start"],
            "end": slot.payload["end"],
            "recurrence": slot.payload.get("recurrence"),
            "participant_emails": participants,
        }
    )
    # The operator confirms this specific before/after pair, not just a booking id or slot id.
    update_id = hashlib.sha256(f"{slot.slot_id}\n{_request_fingerprint(request)}".encode()).hexdigest()
    before = _describe(old_room, source.times)
    after = _describe(room, expected)
    if participants is not None and _email_set(participants) != _email_set(booking.participant_emails):
        before += f" · Приглашённые: {', '.join(booking.participant_emails) or 'нет'}"
        after += f" · Приглашённые: {', '.join(participants) or 'нет'}"
    return UpdatePlan(
        review=BookingUpdate(
            update_id=update_id,
            slot_id=slot.slot_id,
            title=str(slot.payload["title"]),
            before=before,
            after=after,
        ),
        request=request,
        source=booking,
        added_times=added,
        old_times=source.times,
        times=expected,
    )


def _has_exceptions(booking: BookingDTO) -> bool:
    # A master lists the original dates of its edited occurrences among the deleted ones.
    return bool(booking.deleted_occurrences or booking.modified_occurrences)


def _shortens_series(slot: BookableSlot, target: set[Occurrence], source: _Source, now: dtm.datetime) -> bool:
    """A series with edited or deleted dates may only lose its last dates: BMP deletes them one by one."""
    booking = source.booking
    old = auto_recurrence_fields(booking.recurrence)
    new = slot.payload.get("recurrence")
    if old is None or not isinstance(new, dict) or booking.room_id != slot.payload.get("room_id"):
        return False
    cadence = (str(new["weekday"]), int(new.get("interval", 1)), str(new["start_date"]))
    if (
        cadence != (old["weekday"], int(old["interval"]), old["start_date"])
        or str(new["until_date"]) >= old["until_date"]
    ):
        return False
    first = (
        dtm.datetime.fromisoformat(str(slot.payload["start"])),
        dtm.datetime.fromisoformat(str(slot.payload["end"])),
    )
    if first != (booking.start_time, booking.end_time):
        return False
    until = dtm.date.fromisoformat(str(new["until_date"]))
    removed = {time for time in source.times if time[0].astimezone(MSK).date() > until}
    # Dates the series keeps must be teaching dates; edited occurrences are matched separately.
    if source.times - removed - target:
        return False
    return bool(removed) and all(start >= now for start, _ in removed)


def _occurrence_source(slot: BookableSlot, source: _Source, now: dtm.datetime) -> _Source | None:
    if slot.previous_placement is None:
        return None
    room, start, end = slot.previous_placement
    if start < now:
        return None
    booking = source.booking
    if booking.occurrence_original_start == start:
        return _Source(booking, source.times, start) if min(source.times)[0] >= now else None
    if booking.room_id != room or (start, end) not in source.times:
        return None
    if booking.recurrence:
        return _Source(booking, {(start, end)}, start)
    if booking.series_booking_id is None:
        return source
    return None


def _whole_booking_fits(slot: BookableSlot, target: set[Occurrence], source: _Source, now: dtm.datetime) -> bool:
    booking = source.booking
    recurring = slot.payload.get("recurrence")
    if bool(booking.recurrence) != bool(recurring):
        return False
    if _has_exceptions(booking):
        return _shortens_series(slot, target, source, now)
    if not booking.can_cancel:
        return False
    old_recurrence = auto_recurrence_fields(booking.recurrence)
    if recurring and old_recurrence is None:
        return False
    same_room = booking.room_id == slot.payload.get("room_id")
    if same_room and source.times == target:
        return False
    if recurring:
        # Do not reinterpret a series from a different teaching window as a move.
        first_old, last_old = min(source.times)[0], max(source.times)[0]
        first_new, last_new = min(target)[0], max(target)[0]
        if max(first_old.date(), first_new.date()) > min(last_old.date(), last_new.date()):
            return False
    # Changing a past date/room would rewrite history. A tail change with the old dates intact is OK.
    removed = source.times - target if same_room else source.times
    added = target - source.times if same_room else target
    return all(start >= now for start, _ in removed | added)


def _future_moves(
    slot: BookableSlot, coverage: BookingCoverage, source: _Source, now: dtm.datetime
) -> list[tuple[BookableSlot, set[Occurrence], _Source]]:
    """Edit each remaining occurrence if moving the master would rewrite past dates."""
    if not slot.payload.get("recurrence") or not auto_recurrence_fields(source.booking.recurrence):
        return []
    if min(source.times)[0] >= now or source.booking.series_booking_id is not None:
        return []
    old = sorted(time for time in source.times if time[0] >= now)
    new = sorted(time for time in coverage.missing if time[0] >= now)
    if not old or len(old) != len(new):
        return []
    # A weekly series on either timetable has one meeting per week. Equal spacing and
    # a constant shift (within the week) give a deterministic pairing of the remaining dates.
    deltas = {(after[0].date() - before[0].date()).days for before, after in zip(old, new, strict=True)}
    if len(deltas) != 1 or abs(next(iter(deltas))) >= 7:
        return []
    result = []
    for (old_start, old_end), (new_start, new_end) in zip(old, new, strict=True):
        target = replace(
            slot,
            payload={
                **slot.payload,
                "start": new_start.isoformat(),
                "end": new_end.isoformat(),
                "recurrence": None,
            },
        )
        result.append((target, {(new_start, new_end)}, _Source(source.booking, {(old_start, old_end)}, old_start)))
    return result


def plan_updates(
    slots: list[BookableSlot],
    auto_bookings: list[BookingDTO],
    coverages: dict[str, BookingCoverage],
    *,
    now: dtm.datetime,
) -> tuple[list[UpdatePlan], set[str], set[str]]:
    """Return unambiguous edits, ambiguous target slots, and source bookings not to offer for cancellation."""
    sources: dict[tuple[str, tuple[str, ...]], list[_Source]] = defaultdict(list)
    for booking in auto_bookings:
        if not (booking.outlook_booking_id and booking.room_id and booking.recurrence_complete):
            continue
        times = set(iter_booking_occurrences(booking_as_dict(booking)))
        if times:
            sources[_key(booking.title, booking.categories)].append(_Source(booking, times))

    retained: dict[str, dict[str, set[Occurrence]]] = defaultdict(dict)
    for slot_id, coverage in coverages.items():
        for booking in coverage.matches:
            if booking_id := booking.data.get("outlook_booking_id"):
                retained[booking_id][slot_id] = coverage.expected & booking.occurrences

    choices: dict[str, list[_Source]] = defaultdict(list)
    protected: set[str] = set()
    for slot in slots:
        coverage = coverages[slot.slot_id]
        if not (slot.bookable and coverage.expected and slot.previous_placement and not coverage.covered):
            continue
        if min(coverage.expected)[0] < now:
            continue
        for candidate in sources[_key(slot.payload["title"], slot.payload.get("categories"))]:
            if source := _occurrence_source(slot, candidate, now):
                claimed = retained.get(candidate.booking.outlook_booking_id or "", {})
                if not any(times & source.times for times in claimed.values()):
                    choices[slot.slot_id].append(source)
                    protected.add(source.booking_id)

    for slot in slots:
        coverage = coverages[slot.slot_id]
        if not (slot.bookable and coverage.expected) or slot.previous_placement is not None:
            continue
        for source in sources[_key(slot.payload["title"], slot.payload.get("categories"))]:
            if source.booking_id in protected:
                continue
            if source.booking_id in retained and set(retained[source.booking_id]) - {slot.slot_id}:
                continue
            if any(
                source.booking_id not in (booking.get("outlook_booking_id"), booking.get("series_booking_id"))
                for booking in coverage.bookings
            ):
                continue
            if _whole_booking_fits(slot, coverage.expected, source, now):
                choices[slot.slot_id].append(source)

    # If a whole-series move can't preserve past meetings, look for a pairing of
    # future occurrences instead. A source must still be unique across all targets.
    future: dict[str, list[list[tuple[BookableSlot, set[Occurrence], _Source]]]] = defaultdict(list)
    for slot in slots:
        coverage = coverages[slot.slot_id]
        if (
            not (slot.bookable and coverage.expected)
            or slot.previous_placement is not None
            or choices.get(slot.slot_id)
        ):
            continue
        for source in sources[_key(slot.payload["title"], slot.payload.get("categories"))]:
            if source.booking_id in protected or set(retained.get(source.booking_id, {})) - {slot.slot_id}:
                continue
            if moves := _future_moves(slot, coverage, source, now):
                future[slot.slot_id].append(moves)

    uses = Counter(source.booking_id for options in choices.values() for source in options if source.anchor is None)
    uses.update(moves[0][2].booking_id for options in future.values() for moves in options)
    anchor_uses = Counter(
        source.identity for options in choices.values() for source in options if source.anchor is not None
    )
    plans = []
    ambiguous = set()
    for slot in slots:
        options = choices.get(slot.slot_id, [])
        if options:
            source = options[0]
            use_count = uses[source.booking_id] if source.anchor is None else anchor_uses[source.identity]
            if len(options) != 1 or use_count != 1:
                ambiguous.add(slot.slot_id)
                continue
            protected.add(source.booking_id)
            plans.append(_as_plan(slot, coverages[slot.slot_id].expected, source))
        elif alternatives := future.get(slot.slot_id):
            moves = alternatives[0]
            source_id = moves[0][2].booking_id
            if len(alternatives) != 1 or uses[source_id] != 1:
                ambiguous.add(slot.slot_id)
                continue
            protected.add(source_id)
            plans.extend(_as_plan(target, times, source) for target, times, source in moves)
    invitations = _participant_plans(slots, auto_bookings, coverages, plans, ambiguous, retained, now)
    protected.update(plan.request.booking_id for plan in invitations)
    return [*plans, *invitations], ambiguous, protected


def _participant_plans(
    slots: list[BookableSlot],
    auto_bookings: list[BookingDTO],
    coverages: dict[str, BookingCoverage],
    placement_plans: list[UpdatePlan],
    ambiguous: set[str],
    retained: dict[str, dict[str, set[Occurrence]]],
    now: dtm.datetime,
) -> list[UpdatePlan]:
    """Change invitations only on uniquely matched future meetings, without rewriting series exceptions."""
    by_id = {booking.outlook_booking_id: booking for booking in auto_bookings if booking.outlook_booking_id}
    whole_updates = {plan.request.booking_id for plan in placement_plans if plan.request.occurrence_start is None}
    reserved: dict[str, set[Occurrence]] = defaultdict(set)
    for plan in placement_plans:
        reserved[plan.request.booking_id].update(plan.old_times)
    candidates: dict[tuple[str, dtm.datetime | None], UpdatePlan] = {}
    conflicting: set[tuple[str, dtm.datetime | None]] = set()
    for slot in slots:
        coverage = coverages[slot.slot_id]
        if not slot.bookable or slot.slot_id in ambiguous or coverage.uncertain:
            continue
        wanted = slot.payload.get("participant_emails", [])
        if not any(
            _email_set(wanted) != _email_set(booking.participant_emails)
            for match in coverage.matches
            if (booking := by_id.get(match.data.get("outlook_booking_id"))) is not None
        ):
            continue
        counts = Counter(time for match in coverage.matches for time in coverage.expected & match.occurrences)
        if any(count > 1 for time, count in counts.items() if time[0] >= now):
            ambiguous.add(slot.slot_id)
            continue
        for match in coverage.matches:
            booking = by_id.get(match.data.get("outlook_booking_id"))
            if booking is None or not booking.recurrence_complete:
                continue
            if _email_set(wanted) == _email_set(booking.participant_emails):
                continue
            root_id = booking.series_booking_id or str(booking.outlook_booking_id)
            if root_id in whole_updates:
                continue
            recurrence = auto_recurrence_fields(booking.recurrence)
            if booking.recurrence and recurrence is None:
                ambiguous.add(slot.slot_id)
                continue
            times = {time for time in coverage.expected & match.occurrences if time[0] >= now}
            times -= reserved.get(root_id, set())
            if not times:
                continue
            whole = (
                not booking.series_booking_id
                and not _has_exceptions(booking)
                and times == match.occurrences
                and len(retained.get(str(booking.outlook_booking_id), {})) == 1
                and not reserved.get(root_id)
            )
            sources = (
                [_Source(booking, times)]
                if whole
                else [
                    _Source(
                        booking,
                        {time},
                        booking.occurrence_original_start or time[0]
                        if booking.recurrence or booking.series_booking_id
                        else None,
                    )
                    for time in sorted(times)
                ]
            )
            for source in sources:
                start, end = (booking.start_time, booking.end_time) if source.anchor is None else min(source.times)
                target = replace(
                    slot,
                    payload={
                        **slot.payload,
                        "start": start.isoformat(),
                        "end": end.isoformat(),
                        "recurrence": recurrence if source.anchor is None else None,
                    },
                )
                plan = _as_plan(target, source.times, source)
                key = plan.request.booking_id, plan.request.occurrence_start
                if key in conflicting:
                    ambiguous.add(slot.slot_id)
                    continue
                if previous := candidates.get(key):
                    if _request_fingerprint(previous.request) != _request_fingerprint(plan.request):
                        ambiguous.update((previous.review.slot_id, slot.slot_id))
                        conflicting.add(key)
                        del candidates[key]
                    continue
                candidates[key] = plan
    return [plan for plan in candidates.values() if plan.review.slot_id not in ambiguous]
