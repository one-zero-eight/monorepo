import datetime as dtm
import uuid
from collections.abc import Iterable

import httpx
from fastapi import HTTPException, status

from src.clients.room_booking import ApiError, ResponseValidationError, TransportError
from src.schedule_assistant.modules.bookings import jobs
from src.schedule_assistant.modules.bookings.client import BookingClient, booking_as_dict
from src.schedule_assistant.modules.bookings.match import (
    MSK,
    Occurrence,
    iter_booking_occurrences,
    same_booking_identity,
    strip_auto_booking_title_prefix,
)
from src.schedule_assistant.modules.bookings.review import ReviewIndex, build_review_index, collect_booking_payloads
from src.schedule_assistant.modules.bookings.schemas import (
    BookingJob,
    BookingJobItem,
    BookingReview,
    BookJobRequest,
    CancelJobRequest,
    JobKind,
    ReviewKind,
    RoomWindow,
    UpdateJobRequest,
)
from src.schedule_assistant.modules.bookings.updates import UpdatePlan
from src.schedule_assistant.modules.issues.booking_slots import build_bookable_slots
from src.schedule_assistant.modules.issues.booking_window import BOOKING_FETCH_MAX_DAYS, resolve_booking_fetch_window
from src.schedule_assistant.modules.issues.meetings import meeting_instructor_ids
from src.schedule_assistant.modules.schedule_config.repository import ScheduleConfigRepository
from src.schedule_assistant.modules.schedule_config.schemas import TermConfig
from src.schedule_assistant.modules.schedule_config.semester_windows import union_semester_window
from src.schedule_assistant.utcnow import utcnow

ROOM_BOOKING_ERRORS = (httpx.HTTPError, ApiError, TransportError, ResponseValidationError)


def _require_term(config: ScheduleConfigRepository) -> TermConfig:
    term = config.get_term()
    if term is None:
        raise HTTPException(status_code=404, detail="Schedule term config is required for booking review")
    return term


def _booking_window(term: TermConfig) -> tuple[dtm.datetime, dtm.datetime] | None:
    window = union_semester_window(term)
    return resolve_booking_fetch_window(window.start_date, window.end_date)


def _mark_outside_window(index: ReviewIndex) -> None:
    for reviewed in index.slots.values():
        if reviewed.review_kind != ReviewKind.UPDATE:
            reviewed.review_kind = ReviewKind.UNKNOWN
    for program in index.tree.programs:
        for course in program.courses:
            for component in course.components:
                for slot in component.slots:
                    if slot.review_kind != ReviewKind.UPDATE:
                        slot.review_kind = ReviewKind.UNKNOWN
                        slot.bookable = False
                        slot.disabled_reason = "Outside the checked booking window"


async def _load_review_index(config: ScheduleConfigRepository, *, booking_client: BookingClient) -> ReviewIndex:
    term = _require_term(config)
    try:
        rooms = await booking_client.get_rooms()
        known_room_ids = {room.id for room in config.get_rooms().rooms} | {room.id for room in rooms}
        slots = build_bookable_slots(config.get_courses(), config.get_sections(), term, known_room_ids)
        emails_by_instructor = {
            instructor.id: instructor.email.strip()
            for instructor in config.get_instructors().instructors
            if instructor.email
        }
        for slot in slots:
            slot.payload["participant_emails"] = _participant_emails(slot.meeting.instructor, emails_by_instructor)
        window = _booking_window(term)
        semester = union_semester_window(term)
        auto_start = window[0] if window else dtm.datetime.combine(semester.start_date, dtm.time.min, tzinfo=MSK)
        auto_end = dtm.datetime.combine(semester.end_date, dtm.time.max, tzinfo=MSK)
        existing_bookings = await booking_client.get_all_bookings(*window) if window else []
        auto_bookings = await booking_client.get_auto_bookings(auto_start, auto_end)
    except ROOM_BOOKING_ERRORS as error:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Failed to load bookings from room-booking: {error}"
        ) from error
    index = build_review_index(slots, auto_bookings=auto_bookings, existing_bookings=existing_bookings)
    if window is None:
        _mark_outside_window(index)
    return index


async def get_booking_review(config: ScheduleConfigRepository, *, booking_client: BookingClient) -> BookingReview:
    return (await _load_review_index(config, booking_client=booking_client)).tree


def _job_running(job_id: str) -> HTTPException:
    return HTTPException(
        status_code=409, detail=f"Booking job {job_id} is still running; stop it or wait for it to end"
    )


def _begin_review() -> jobs.JobHead:
    """Pin the booking history before reading Outlook so a concurrent job can't stale this review."""
    head = jobs.review_head()
    if head.running and head.job_id is not None:
        raise _job_running(head.job_id)
    return head


def _vacated(room_id: str, times: Iterable[Occurrence]) -> list[RoomWindow]:
    """Future room times that a change frees; the job checks later that the room has applied it."""
    now = utcnow()
    return [RoomWindow(room_id=room_id, start=start, end=end) for start, end in sorted(times) if start >= now]


def _create(
    job_id: str,
    kind: JobKind,
    items: list[BookingJobItem],
    created_by: str,
    head: jobs.JobHead,
    *,
    booking_client: BookingClient,
) -> BookingJob:
    if not items:
        raise HTTPException(status_code=400, detail="Nothing to send: every selected slot is booked or skipped")
    try:
        return jobs.create_job(job_id, kind, items, created_by, expected_head=head, booking_client=booking_client)
    except jobs.JobRunningError as error:
        raise _job_running(error.job_id) from error
    except jobs.BookingReviewOutdatedError as error:
        raise HTTPException(409, "Another job started while reading Outlook. Refresh the booking review.") from error


def _participant_emails(instructor: str | list[str] | None, emails_by_instructor: dict[str, str]) -> list[str]:
    emails: dict[str, str] = {}
    for instructor_id in meeting_instructor_ids(instructor):
        email = emails_by_instructor.get(instructor_id)
        if email:
            emails.setdefault(email.casefold(), email)
    return list(emails.values())


async def start_book_job(
    config: ScheduleConfigRepository, request: BookJobRequest, created_by: str, *, booking_client: BookingClient
) -> BookingJob:
    """Invite the scheduled instructors when creating each meeting, including split series and replacements."""
    head = _begin_review()
    index = await _load_review_index(config, booking_client=booking_client)
    job_id = uuid.uuid4().hex
    items: list[BookingJobItem] = []
    for slot_id in dict.fromkeys(request.slot_ids):
        if slot_id not in index.slots:
            raise HTTPException(status_code=404, detail=f"Unknown booking slot {slot_id}")
        for payload in collect_booking_payloads(index, [slot_id], request.conflict_modes):
            operation_id = f"sa.{job_id}.{len(items)}"
            items.append(
                BookingJobItem(
                    index=len(items),
                    title=str(payload["title"]),
                    room_id=payload["room_id"],
                    start=dtm.datetime.fromisoformat(payload["start"]),
                    end=dtm.datetime.fromisoformat(payload["end"]),
                    recurring=payload.get("recurrence") is not None,
                    request={**payload, "operation_id": operation_id},
                )
            )
    return _create(job_id, JobKind.BOOK, items, created_by, head, booking_client=booking_client)


async def start_cancel_job(
    config: ScheduleConfigRepository, request: CancelJobRequest, created_by: str, *, booking_client: BookingClient
) -> BookingJob:
    """Only extras that review allows to cancel: cancelling a series removes all its dates."""
    head = _begin_review()
    index = await _load_review_index(config, booking_client=booking_client)
    extras = {extra.extra_id: extra for extra in index.tree.extra_auto_bookings}
    items: list[BookingJobItem] = []
    for extra_id in dict.fromkeys(request.extra_ids):
        extra = extras.get(extra_id)
        if extra is None:
            raise HTTPException(status_code=404, detail=f"Unknown extra booking {extra_id}")
        if not extra.can_cancel or extra.outlook_booking_id is None:
            raise HTTPException(status_code=409, detail=f"Cannot safely cancel the whole booking: {extra.label}")
        items.append(
            BookingJobItem(
                index=len(items),
                title=extra.label,
                room_id=extra.room_id,
                start=extra.start,
                end=extra.end,
                booking_id=extra.outlook_booking_id,
                vacated=_vacated(extra.room_id, iter_booking_occurrences(index.extras[extra_id])),
            )
        )
    return _create(uuid.uuid4().hex, JobKind.CANCEL, items, created_by, head, booking_client=booking_client)


async def _check_update_availability(plans: list[UpdatePlan], *, booking_client: BookingClient) -> None:
    """Only look up new occupancies. Shortening a series does not need another FreeBusy read."""
    additions = sorted((start, end, index) for index, plan in enumerate(plans) for start, end in plan.added_times)
    latest_end: dict[str, dtm.datetime] = {}
    for start, end, index in additions:
        room_id = plans[index].request.room_id
        if room_id in latest_end and start < latest_end[room_id]:
            raise HTTPException(409, f"Selected updates overlap in room {room_id} at {start:%d.%m %H:%M}")
        latest_end[room_id] = end

    while additions:
        start = additions[0][0]
        cutoff = start + dtm.timedelta(days=BOOKING_FETCH_MAX_DAYS)
        batch = [entry for entry in additions if entry[1] <= cutoff]
        if not batch:
            raise HTTPException(400, "A planned meeting exceeds the Outlook availability window")
        additions = [entry for entry in additions if entry[1] > cutoff]
        rooms = sorted({plans[index].request.room_id for _, _, index in batch})
        try:
            busy = await booking_client.get_all_bookings(start, max(end for _, end, _ in batch), room_ids=rooms)
        except ROOM_BOOKING_ERRORS as error:
            raise HTTPException(502, f"Could not check the new room availability: {error}") from error
        occupied = [
            (data, iter_booking_occurrences(data))
            for booking in busy
            if (booking.busy_type or "").casefold() != "free"
            for data in [booking_as_dict(booking)]
        ]
        for target_start, target_end, index in batch:
            plan = plans[index]
            source = booking_as_dict(plan.source)
            room_id = plan.request.room_id
            for data, occurrences in occupied:
                if data.get("room_id") != room_id:
                    continue
                existing = set(occurrences)
                if room_id == plan.request.expected.room_id:
                    # FreeBusy can describe the old reservation without a UID. Discount only the
                    # exact old windows of a booking for which the room actually replied.
                    own_hold = (
                        data.get("source") == "free_busy"
                        and plan.source.room_response in {"Accept", "Tentative"}
                        and strip_auto_booking_title_prefix(data["title"])
                        == strip_auto_booking_title_prefix(plan.source.title)
                    )
                    if same_booking_identity(data, source) or own_hold:
                        existing -= plan.old_times
                if any(target_start < end and start < target_end for start, end in existing):
                    raise HTTPException(409, f"Room {room_id} is busy at {target_start:%d.%m %H:%M}: {data['title']}")


async def start_update_job(
    config: ScheduleConfigRepository, request: UpdateJobRequest, created_by: str, *, booking_client: BookingClient
) -> BookingJob:
    head = _begin_review()
    index = await _load_review_index(config, booking_client=booking_client)
    plans = []
    for update_id in dict.fromkeys(request.update_ids):
        plan = index.updates.get(update_id)
        if plan is None:
            raise HTTPException(409, "The planned update changed; refresh the booking review")
        plans.append(plan)
    await _check_update_availability(plans, booking_client=booking_client)
    return _create(
        uuid.uuid4().hex,
        JobKind.UPDATE,
        [
            BookingJobItem(
                index=index,
                title=plan.review.title,
                room_id=plan.request.room_id,
                start=plan.request.start,
                end=plan.request.end,
                recurring=plan.request.recurrence is not None,
                request=plan.request.model_dump(mode="json"),
                vacated=_vacated(
                    plan.request.expected.room_id,
                    plan.old_times
                    if plan.request.room_id != plan.request.expected.room_id
                    else plan.old_times - plan.times,
                ),
            )
            for index, plan in enumerate(plans)
        ],
        created_by,
        head,
        booking_client=booking_client,
    )


def get_job(job_id: str) -> BookingJob:
    job = jobs.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Booking job not found")
    return job


def stop_job(job_id: str) -> BookingJob:
    get_job(job_id)
    jobs.request_stop(job_id)
    return get_job(job_id)


async def check_job(job_id: str, *, booking_client: BookingClient) -> BookingJob:
    try:
        job = await jobs.check_job(job_id, booking_client=booking_client)
    except jobs.JobRunningError as error:
        raise HTTPException(409, "The job is still sending; check the rooms after it ends") from error
    except ROOM_BOOKING_ERRORS as error:
        if isinstance(error, ApiError) and error.status_code == 503:
            raise HTTPException(503, "Exchange throttles BMP; check the rooms again in a few minutes") from error
        raise HTTPException(502, f"Could not read the rooms' answers and availability: {error}") from error
    if job is None:
        raise HTTPException(status_code=404, detail="Booking job not found")
    return job
