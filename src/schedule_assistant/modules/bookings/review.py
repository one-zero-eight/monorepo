import datetime as dtm
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from src.schedule_assistant.modules.bookings.client import BookingDTO, booking_as_dict
from src.schedule_assistant.modules.bookings.match import (
    BookingCoverage,
    BookingMatcher,
    Conflict,
    auto_recurrence_fields,
    iter_payload_occurrences,
    parse_booking_datetime,
    strip_auto_booking_title_prefix,
)
from src.schedule_assistant.modules.bookings.schemas import (
    BookingReview,
    ConflictHit,
    ConflictMode,
    ExtraAutoBooking,
    ReviewComponent,
    ReviewCourse,
    ReviewKind,
    ReviewProgram,
    ReviewSlot,
)
from src.schedule_assistant.modules.bookings.updates import UpdatePlan, plan_updates
from src.schedule_assistant.modules.issues.booking_slots import BookableSlot
from src.schedule_assistant.utcnow import utcnow

_WEEKDAY_NAME_RU = (
    "Понедельник",
    "Вторник",
    "Среда",
    "Четверг",
    "Пятница",
    "Суббота",
    "Воскресенье",
)

_EVERY_WEEKDAY_RU = {
    "monday": "Каждый понедельник",
    "tuesday": "Каждый вторник",
    "wednesday": "Каждую среду",
    "thursday": "Каждый четверг",
    "friday": "Каждую пятницу",
    "saturday": "Каждую субботу",
    "sunday": "Каждое воскресенье",
}


@dataclass
class ReviewedSlot:
    slot: BookableSlot
    review_kind: ReviewKind | None
    coverage: BookingCoverage
    conflicts: list[Conflict]


@dataclass
class ReviewIndex:
    slots: dict[str, ReviewedSlot]
    tree: BookingReview
    updates: dict[str, UpdatePlan]
    extras: dict[str, dict[str, Any]]
    "Outlook data of each extra booking, by extra_id"


def _format_clock(clock: str) -> str:
    if len(clock) >= 5:
        return clock[:5]
    return clock


def _room_suffix(room: str | None) -> str:
    if not room:
        return ""
    return f" ({room})"


def _weekly_when(weekday: str, start_time: str, end_time: str, room: str | None) -> str:
    key = weekday.strip().lower()
    phrase = _EVERY_WEEKDAY_RU.get(key, f"Каждый {weekday.strip().lower() or 'день'}")
    return f"{phrase} {_format_clock(start_time)}–{_format_clock(end_time)}{_room_suffix(room)}"


def _occurrence_when(start: dtm.datetime, end: dtm.datetime, room: str | None) -> str:
    date = f"{start.day:02d}.{start.month:02d}.{start.year}"
    weekday = _WEEKDAY_NAME_RU[start.weekday()]
    return (
        f"{weekday} {date} {_format_clock(start.strftime('%H:%M:%S'))}–{_format_clock(end.strftime('%H:%M:%S'))}"
        f"{_room_suffix(room)}"
    )


def _slot_date_label(payload: dict[str, Any]) -> str:
    recurrence = payload.get("recurrence")
    if isinstance(recurrence, dict):
        return str(recurrence.get("weekday") or "").strip().upper() or "WEEKLY"
    start = parse_booking_datetime(str(payload["start"]))
    return start.date().isoformat()


def _slot_times(payload: dict[str, Any]) -> tuple[str, str]:
    start = parse_booking_datetime(str(payload["start"]))
    end = parse_booking_datetime(str(payload["end"]))
    return start.strftime("%H:%M:%S"), end.strftime("%H:%M:%S")


def slot_label(payload: dict[str, Any], *, room: str | None, disabled_reason: str | None) -> str:
    recurrence = payload.get("recurrence")
    if isinstance(recurrence, dict):
        start_time, end_time = _slot_times(payload)
        label = _weekly_when(str(recurrence.get("weekday") or ""), start_time, end_time, room)
        if int(recurrence.get("interval", 1)) == 2:
            label += f" · Every other week (first: {recurrence['start_date']})"
    else:
        start = parse_booking_datetime(str(payload["start"]))
        end = parse_booking_datetime(str(payload["end"]))
        label = _occurrence_when(start, end, room)
    if disabled_reason:
        return f"{label} ({disabled_reason})"
    return label


def _component_label(component_tag: str, audiences: tuple[str, ...]) -> str:
    audience_text = ", ".join(audiences)
    return f"{component_tag} · {audience_text}" if audience_text else component_tag


def _review_kind(coverage: BookingCoverage, conflicts: list[Conflict]) -> ReviewKind:
    if conflicts:
        return ReviewKind.CONFLICT
    if not coverage.matches:
        return ReviewKind.READY
    if not coverage.complete:
        return ReviewKind.UNKNOWN
    responses = {booking.get("room_response") for booking in coverage.bookings}
    if responses == {"Accept"}:
        return ReviewKind.BOOKED
    if "Decline" in responses:
        return ReviewKind.DECLINED
    if responses <= {"Accept", "Tentative"}:
        return ReviewKind.PENDING_APPROVAL
    return ReviewKind.UNKNOWN


def _review_slot(slot: BookableSlot, matcher: BookingMatcher) -> ReviewedSlot:
    coverage = matcher.coverage(slot.payload)
    if not slot.bookable:
        return ReviewedSlot(slot, None, coverage, [])
    conflicts = matcher.conflicts(slot.payload, coverage)
    return ReviewedSlot(slot, _review_kind(coverage, conflicts), coverage, conflicts)


def _can_split(slot: BookableSlot) -> bool:
    return isinstance(slot.payload.get("recurrence"), dict)


def _conflict_hits(reviewed: ReviewedSlot) -> list[ConflictHit]:
    hits: list[ConflictHit] = []
    for start, end, bookings in reviewed.conflicts:
        for booking in bookings:
            hits.append(
                ConflictHit(
                    start=start,
                    end=end,
                    title=str(booking.get("title") or "booking"),
                    room_id=str(booking.get("room_id") or reviewed.slot.payload.get("room_id") or ""),
                )
            )
    return hits


def _to_review_slot(reviewed: ReviewedSlot) -> ReviewSlot:
    slot = reviewed.slot
    payload = slot.payload
    start_time, end_time = _slot_times(payload)
    coverage = reviewed.coverage
    bookings = coverage.bookings
    responses = {booking.get("room_response") or "Unknown" for booking in bookings}
    booking_ids = sorted(
        {str(booking["outlook_booking_id"]) for booking in bookings if booking.get("outlook_booking_id")}
    )
    dates = sorted({start.date().isoformat() for start, _ in coverage.expected})
    return ReviewSlot(
        slot_id=slot.slot_id,
        label=slot_label(payload, room=payload.get("room_id"), disabled_reason=slot.disabled_reason),
        date=_slot_date_label(payload),
        start_time=start_time,
        end_time=end_time,
        room=payload.get("room_id"),
        bookable=slot.bookable,
        disabled_reason=slot.disabled_reason,
        recurring=isinstance(payload.get("recurrence"), dict),
        review_kind=reviewed.review_kind,
        partially_booked=slot.bookable and bool(coverage.covered),
        can_split=_can_split(slot) and reviewed.review_kind == ReviewKind.CONFLICT and not coverage.matches,
        conflicts=_conflict_hits(reviewed),
        room_response=next(iter(responses)) if len(responses) == 1 else "Unknown",
        booking_ids=booking_ids,
        recurrence_start=dates[0] if dates and _can_split(slot) else None,
        recurrence_end=dates[-1] if dates and _can_split(slot) else None,
        occurrence_dates=dates,
        covered_dates=sorted({start.date().isoformat() for start, _ in coverage.covered}),
        missing_dates=sorted({start.date().isoformat() for start, _ in coverage.missing}),
        can_cancel=bool(bookings) and all(booking.get("can_cancel", False) for booking in bookings),
    )


def _extra_label(booking: dict[str, Any]) -> str:
    title = strip_auto_booking_title_prefix(str(booking.get("title") or "booking"))
    room = str(booking.get("room_id") or "") or None
    start = parse_booking_datetime(str(booking["start"]))
    end = parse_booking_datetime(str(booking["end"]))
    recurrence = auto_recurrence_fields(booking.get("recurrence"))
    if recurrence:
        when = _weekly_when(
            recurrence["weekday"],
            start.strftime("%H:%M:%S"),
            end.strftime("%H:%M:%S"),
            room,
        )
    else:
        when = _occurrence_when(start, end, room)
    return f"{title} · {when}"


def build_review_index(
    slots: list[BookableSlot],
    *,
    auto_bookings: list[BookingDTO],
    existing_bookings: list[BookingDTO],
    now: dtm.datetime | None = None,
) -> ReviewIndex:
    matcher = BookingMatcher(map(booking_as_dict, auto_bookings), map(booking_as_dict, existing_bookings))

    reviewed_by_id: dict[str, ReviewedSlot] = {}
    grouped: dict[str, dict[str, dict[str, list[ReviewedSlot]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(list))
    )
    for slot in slots:
        reviewed = _review_slot(slot, matcher)
        reviewed_by_id[slot.slot_id] = reviewed
        grouped[slot.program_name or "Unknown program"][slot.meeting.course_name][slot.component_id].append(reviewed)

    updates, ambiguous, protected = plan_updates(
        slots, auto_bookings, {slot_id: row.coverage for slot_id, row in reviewed_by_id.items()}, now=now or utcnow()
    )
    for slot_id in ambiguous:
        reviewed_by_id[slot_id].review_kind = ReviewKind.UNKNOWN
    placements = []
    invitations = []
    for plan in updates:
        if plan.request.participant_emails is not None:
            invitations.append(plan.review)
            continue
        placements.append(plan.review)
        reviewed_by_id[plan.review.slot_id].review_kind = ReviewKind.UPDATE

    programs: list[ReviewProgram] = []
    for program_name in sorted(grouped, key=str.casefold):
        courses: list[ReviewCourse] = []
        for course_name in sorted(grouped[program_name], key=str.casefold):
            components: list[ReviewComponent] = []
            for component_id, component_slots in grouped[program_name][course_name].items():
                first = component_slots[0].slot
                components.append(
                    ReviewComponent(
                        component_id=component_id,
                        label=_component_label(first.meeting.component_tag, first.audiences),
                        slots=[_to_review_slot(item) for item in component_slots],
                    )
                )
            courses.append(ReviewCourse(course_id=course_name, name=course_name, components=components))
        programs.append(ReviewProgram(program_id=program_name, name=program_name, courses=courses))

    extra_bookings = {
        extra_id: (booking, can_cancel)
        for extra_id, booking, can_cancel in matcher.extra_bookings(row.coverage for row in reviewed_by_id.values())
        if booking.get("outlook_booking_id") not in protected
    }
    extras = [
        ExtraAutoBooking(
            extra_id=extra_id,
            label=_extra_label(booking),
            room_id=str(booking.get("room_id") or ""),
            start=parse_booking_datetime(str(booking["start"])),
            end=parse_booking_datetime(str(booking["end"])),
            title=str(booking.get("title") or ""),
            outlook_booking_id=booking.get("outlook_booking_id"),
            room_response=booking.get("room_response"),
            can_cancel=can_cancel,
        )
        for extra_id, (booking, can_cancel) in extra_bookings.items()
    ]
    return ReviewIndex(
        slots=reviewed_by_id,
        tree=BookingReview(programs=programs, extra_auto_bookings=extras, updates=placements, invitations=invitations),
        updates={plan.review.update_id: plan for plan in updates},
        extras={extra_id: booking for extra_id, (booking, _) in extra_bookings.items()},
    )


def split_payloads_around_conflicts(
    slot: BookableSlot,
    conflicts: list[tuple[dtm.datetime, dtm.datetime, list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    payload = slot.payload
    recurrence_base = dict(payload.get("recurrence") or {})
    if not recurrence_base:
        return []
    conflict_dates = {start.date() for start, _, _ in conflicts}
    occurrences = [
        (start, end) for start, end in iter_payload_occurrences(payload) if start.date() not in conflict_dates
    ]
    segments: list[list[tuple[dtm.datetime, dtm.datetime]]] = []
    step = dtm.timedelta(weeks=int(recurrence_base.get("interval", 1)))
    for start, end in occurrences:
        if not segments or start - segments[-1][-1][0] != step or end - segments[-1][-1][1] != step:
            segments.append([])
        segments[-1].append((start, end))
    payloads = []
    for segment in segments:
        start, end = segment[0]
        recurrence = {
            **recurrence_base,
            "weekday": start.strftime("%A").lower(),
            "start_date": start.date().isoformat(),
            "until_date": segment[-1][0].date().isoformat(),
        }
        split_payload = {**payload, "start": start.isoformat(), "end": end.isoformat(), "recurrence": recurrence}
        split_payload.pop("deleted_occurrences", None)
        split_payload.pop("modified_occurrences", None)
        payloads.append(split_payload)
    return payloads


def collect_booking_payloads(
    index: ReviewIndex,
    slot_ids: list[str],
    conflict_modes: Mapping[str, ConflictMode | str],
) -> list[dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    for slot_id in slot_ids:
        reviewed = index.slots.get(slot_id)
        if reviewed is None or reviewed.review_kind not in {ReviewKind.READY, ReviewKind.CONFLICT}:
            continue
        if reviewed.coverage.matches:
            continue
        mode = str(conflict_modes.get(slot_id, ConflictMode.SKIP))
        if reviewed.review_kind == ReviewKind.CONFLICT:
            if mode == ConflictMode.SKIP:
                continue
            if mode == ConflictMode.SPLIT:
                if not _can_split(reviewed.slot):
                    continue
                payloads.extend(split_payloads_around_conflicts(reviewed.slot, reviewed.conflicts))
                continue
        payloads.append(dict(reviewed.slot.payload))
    # Instructor addresses are only for reviewing existing meetings, including split series.
    for payload in payloads:
        payload["participant_emails"] = []
    return payloads
