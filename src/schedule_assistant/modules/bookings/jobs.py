"""Booking jobs: the operator's batch of bookings, updates or cancellations, run in the background.

A job and all its items live in one `booking_jobs` row; the page reads it as often as it likes and
finds it again after a reload. The worker sends queued items to room-booking in chunks of
`SEND_CHUNK`, saves after every chunk, and ends `done`; or `stopped` as soon as the operator presses
stop: queued items are skipped, sent ones stay as they are.

A job ends when Outlook has saved its changes, so the next one can start. What happens in the rooms
comes minutes later (scripts/room_booking/experiments, schedule-assistant-january-2027.md):

- a room answers an invitation or a change after many minutes;
- Exchange applies a move or cancellation to the room calendar minutes later, and some rooms never do.

`check_job` follows both for a finished job while the page asks for it: the rooms' answers of the
items still waiting (one status request per `STATUS_CHUNK`), and the rooms' availability at the
vacated times. Polling every booking every few seconds during the job was most of the requests that
got the BMP mailbox throttled in the live run; the page now asks once a minute.

When Exchange throttles BMP (room-booking answers 503 with Retry-After), the job puts the chunk back
in the queue and pauses until then. Every BMP write can be sent again: creating is idempotent by
operation id, an update that is already applied sends nothing, and deleting what is gone counts as
deleted. The same is why a job still `running` after a restart continues on startup.

One job runs at a time.
"""

import asyncio
import datetime as dtm
import hashlib
from collections.abc import Coroutine, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from src.clients.room_booking import (
    ApiError,
    BmpDeleteRequest,
    BmpRoomWindow,
    BmpUpdateRequest,
    ResponseValidationError,
    TransportError,
)
from src.logging_ import logger
from src.schedule_assistant.models import BookingJobRow
from src.schedule_assistant.modules.bookings.client import BookingClient
from src.schedule_assistant.modules.bookings.schemas import (
    BookingJob,
    BookingJobItem,
    JobItemState,
    JobKind,
    JobStatus,
    ReleaseState,
    RoomAnswer,
)
from src.schedule_assistant.storage import get_session_factory
from src.schedule_assistant.utcnow import utcnow

SEND_CHUNK = 8
STATUS_CHUNK = 50
"Bookings per status request"
RELEASE_CHUNK = 500
"Vacated room times per availability request"
FOLLOW_UP = dtm.timedelta(minutes=20)
"After this, a missing answer or release is reported. In the live run rooms that did answer or apply a change did so within about 15 minutes"
ANSWERS = {
    "Accept": RoomAnswer.ACCEPTED,
    "Tentative": RoomAnswer.PENDING_APPROVAL,
    "Decline": RoomAnswer.DECLINED,
}
DEFAULT_PAUSE_S = 60
"When room-booking answers 503 without Retry-After"
STOP_CHECK_S = 2.0
"How often a paused job checks for stop"
ROOM_BOOKING_ERRORS = (httpx.HTTPError, ApiError, TransportError, ResponseValidationError)
UNCONFIRMED_WRITE = "Outlook may have processed this request. Check the calendar before trying again."

_background: set[asyncio.Task[None]] = set()


class JobRunningError(Exception):
    def __init__(self, job_id: str) -> None:
        self.job_id = job_id
        super().__init__(f"Booking job {job_id} is still running")


class BookingReviewOutdatedError(Exception):
    """Another booking job started while the current request was reading Outlook."""


@dataclass(frozen=True)
class JobHead:
    job_id: str | None
    running: bool


def _lock_key(name: str) -> int:
    return int.from_bytes(hashlib.sha256(name.encode()).digest()[:8], signed=True)


def _session() -> Session:
    return get_session_factory()()


def _to_job(row: BookingJobRow) -> BookingJob:
    return BookingJob(
        job_id=row.id,
        kind=JobKind(row.kind),
        status=JobStatus(row.status),
        stop_requested=row.stop_requested,
        created_by=row.created_by,
        created_at=row.created_at,
        updated_at=row.updated_at,
        finished_at=row.finished_at,
        error=row.error,
        paused_until=row.paused_until,
        items=[BookingJobItem.model_validate(item) for item in row.items],
    )


# Storage


def get_job(job_id: str) -> BookingJob | None:
    with _session() as session:
        row = session.get(BookingJobRow, job_id)
        return _to_job(row) if row is not None else None


def current_job() -> BookingJob | None:
    """The latest job: the one the page shows."""
    with _session() as session:
        row = session.scalars(select(BookingJobRow).order_by(BookingJobRow.created_at.desc()).limit(1)).first()
        return _to_job(row) if row is not None else None


def _job_head(session: Session) -> JobHead:
    last = session.execute(
        select(BookingJobRow.id, BookingJobRow.status).order_by(BookingJobRow.created_at.desc()).limit(1)
    ).first()
    return JobHead(last.id, last.status == JobStatus.RUNNING) if last else JobHead(None, False)


def review_head() -> JobHead:
    with _session() as session:
        return _job_head(session)


def create_job(
    job_id: str,
    kind: JobKind,
    items: list[BookingJobItem],
    created_by: str | None,
    *,
    booking_client: BookingClient,
    expected_head: JobHead | None = None,
) -> BookingJob:
    with _session() as session, session.begin():
        # Serializes the "nothing else is running" check with the insert.
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _lock_key("booking-jobs")})
        running = session.scalars(select(BookingJobRow.id).where(BookingJobRow.status == JobStatus.RUNNING)).first()
        if running is not None:
            raise JobRunningError(running)
        if expected_head is not None and _job_head(session) != expected_head:
            raise BookingReviewOutdatedError
        now = utcnow()
        row = BookingJobRow(
            id=job_id,
            kind=kind,
            status=JobStatus.RUNNING,
            stop_requested=False,
            items=[item.model_dump(mode="json") for item in items],
            error=None,
            paused_until=None,
            created_by=created_by,
            created_at=now,
            updated_at=now,
            finished_at=None,
        )
        session.add(row)
        session.flush()
        job = _to_job(row)
    _spawn(run_job(job_id, booking_client=booking_client))
    return job


def request_stop(job_id: str) -> None:
    with _session() as session, session.begin():
        session.execute(
            update(BookingJobRow)
            .where(BookingJobRow.id == job_id, BookingJobRow.status == JobStatus.RUNNING)
            .values(stop_requested=True, updated_at=utcnow())
        )


def _stop_requested(job_id: str) -> bool:
    with _session() as session:
        return bool(session.scalar(select(BookingJobRow.stop_requested).where(BookingJobRow.id == job_id)))


def _save(job: BookingJob) -> None:
    """Write the worker's state. `stop_requested` belongs to the page and is never written here."""
    with _session() as session, session.begin():
        session.execute(
            update(BookingJobRow)
            .where(BookingJobRow.id == job.job_id)
            .values(
                status=job.status,
                items=[item.model_dump(mode="json") for item in job.items],
                error=job.error,
                paused_until=job.paused_until,
                updated_at=utcnow(),
                finished_at=job.finished_at,
            )
        )


@contextmanager
def _job_lock(job_id: str) -> Generator[bool]:
    """Only one worker per job, also across processes. A dead process releases the lock."""
    with _session() as session, session.begin():
        yield bool(session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": _lock_key(job_id)}))


# Worker


def _set(item: BookingJobItem, state: JobItemState, *, error: str | None = None) -> None:
    item.state = state
    item.error = error
    item.updated_at = utcnow()


async def run_job(job_id: str, *, booking_client: BookingClient) -> None:
    with _job_lock(job_id) as acquired:
        if not acquired:
            return
        job = get_job(job_id)
        if job is None or job.status != JobStatus.RUNNING:
            return
        try:
            await _work(job, booking_client=booking_client)
        except Exception as error:  # noqa: BLE001 — the job must end visibly, whatever broke
            logger.exception("Booking job %s failed", job_id)
            job.status = JobStatus.FAILED
            job.error = str(error)
            for item in job.items:
                if item.state == JobItemState.SENDING:
                    _set(item, JobItemState.ERROR, error=UNCONFIRMED_WRITE)
        job.paused_until = None
        job.finished_at = utcnow()
        _save(job)


async def _work(job: BookingJob, *, booking_client: BookingClient) -> None:
    while True:
        if _stop_requested(job.job_id):
            for item in job.items:
                if item.state == JobItemState.QUEUED:
                    _set(item, JobItemState.SKIPPED)
                elif item.state == JobItemState.SENDING:
                    # The worker restarted with a request still unconfirmed. Stop must not resend it.
                    _set(item, JobItemState.ERROR, error=UNCONFIRMED_WRITE)
            job.status = JobStatus.STOPPED
            return
        if job.paused_until is not None:
            wait = (job.paused_until - utcnow()).total_seconds()
            if wait > 0:
                await asyncio.sleep(min(wait, STOP_CHECK_S))
                continue
            job.paused_until = None
            _save(job)
        interrupted = [item for item in job.items if item.state == JobItemState.SENDING]
        queued = [item for item in job.items if item.state == JobItemState.QUEUED]
        chunk = (interrupted or queued)[:SEND_CHUNK]
        if not chunk:
            job.status = JobStatus.DONE
            return
        await _send(job, chunk, booking_client=booking_client)


def _pause_seconds(error: Exception) -> float | None:
    """How long to pause when room-booking says Exchange throttles BMP; None for other errors."""
    if not isinstance(error, ApiError) or error.status_code != 503:
        return None
    value = error.response.headers.get("Retry-After") if error.response is not None else None
    return float(value) if value and value.isdigit() else DEFAULT_PAUSE_S


def _done(item: BookingJobItem, state: JobItemState) -> None:
    _set(item, state)
    if state in (JobItemState.BOOKED, JobItemState.UPDATED):
        item.answer = RoomAnswer.WAITING
    if item.vacated:
        item.release = ReleaseState.PENDING


async def _send(job: BookingJob, chunk: list[BookingJobItem], *, booking_client: BookingClient) -> None:
    for item in chunk:
        _set(item, JobItemState.SENDING)
    _save(job)
    try:
        if job.kind == JobKind.BOOK:
            created = await booking_client.create_bookings([item.request for item in chunk])
            for item, result in zip(chunk, created, strict=True):
                if result.error or result.booking_id is None:
                    _set(item, JobItemState.ERROR, error=result.error or "room-booking returned no booking id")
                else:
                    item.booking_id = result.booking_id
                    item.sent_at = utcnow()
                    _done(item, JobItemState.BOOKED)
        elif job.kind == JobKind.UPDATE:
            updated = await booking_client.update_bookings(
                [BmpUpdateRequest.model_validate(item.request) for item in chunk]
            )
            for item, result in zip(chunk, updated, strict=True):
                if result.updated:
                    item.booking_id = result.booking_id
                    _done(item, JobItemState.UPDATED)
                else:
                    _set(item, JobItemState.ERROR, error=result.error or "Not updated")
        else:
            deleted = await booking_client.delete_bookings(
                [BmpDeleteRequest(booking_id=str(item.booking_id)) for item in chunk]
            )
            for item, result in zip(chunk, deleted, strict=True):
                if result.deleted:
                    _done(item, JobItemState.CANCELLED)
                else:
                    _set(item, JobItemState.ERROR, error=result.error or "Not deleted")
    except ROOM_BOOKING_ERRORS as error:
        if (seconds := _pause_seconds(error)) is not None:
            # Exchange did not run the throttled request; earlier ones of the chunk may have run.
            # Sending the chunk again is safe (see the module docstring).
            logger.warning("Booking job %s paused for %s s: Exchange throttles BMP", job.job_id, seconds)
            for item in chunk:
                _set(item, JobItemState.QUEUED)
            job.paused_until = utcnow() + dtm.timedelta(seconds=seconds)
        else:
            for item in chunk:
                _set(item, JobItemState.ERROR, error=f"room-booking: {error}. {UNCONFIRMED_WRITE}")
    _save(job)


# Rooms after the job


async def check_job(job_id: str, *, booking_client: BookingClient) -> BookingJob | None:
    """Read the rooms' answers and availability for a finished job; None if there is no such job."""
    job = get_job(job_id)
    if job is None:
        return None
    if job.status == JobStatus.RUNNING:
        raise JobRunningError(job_id)
    now = utcnow()
    late = job.finished_at is not None and now - job.finished_at >= FOLLOW_UP
    await _check_answers(job, now, late, booking_client=booking_client)
    await _check_release(job, now, late, booking_client=booking_client)
    _save(job)
    return job


async def _check_answers(job: BookingJob, now: dtm.datetime, late: bool, *, booking_client: BookingClient) -> None:
    waiting = [item for item in job.items if item.answer == RoomAnswer.WAITING and item.booking_id]
    for offset in range(0, len(waiting), STATUS_CHUNK):
        chunk = waiting[offset : offset + STATUS_CHUNK]
        statuses = await booking_client.booking_status([str(item.booking_id) for item in chunk])
        for item, status in zip(chunk, statuses, strict=True):
            item.answer_checked_at = now
            if not status.exists:
                # Deleted since, e.g. by a later shortening of its series: nothing is left to answer.
                item.answer = None
                continue
            answer = ANSWERS.get(str(status.room_response)) if not status.error else None
            if answer is not None:
                item.answer = answer
            elif late:
                item.answer = RoomAnswer.NO_ANSWER


async def _check_release(job: BookingJob, now: dtm.datetime, late: bool, *, booking_client: BookingClient) -> None:
    checking = [item for item in job.items if item.release in (ReleaseState.PENDING, ReleaseState.HELD)]
    # A vacated time that has passed no longer matters.
    windows = list({(w.room_id, w.start, w.end): w for item in checking for w in item.vacated if w.end > now})
    released: dict[tuple[str, dtm.datetime, dtm.datetime], bool | None] = {}
    for offset in range(0, len(windows), RELEASE_CHUNK):
        keys = windows[offset : offset + RELEASE_CHUNK]
        rows = await booking_client.room_release(
            [BmpRoomWindow(room_id=room_id, start=start, end=end) for room_id, start, end in keys]
        )
        released.update((key, row.released) for key, row in zip(keys, rows, strict=True))
    for item in checking:
        # Unknown availability does not count as free.
        item.held = [w for w in item.vacated if w.end > now and released[(w.room_id, w.start, w.end)] is not True]
        item.release_checked_at = now
        if not item.held:
            item.release = ReleaseState.RELEASED
        elif late:
            item.release = ReleaseState.HELD
        else:
            item.release = ReleaseState.PENDING


# Background tasks


def _spawn(coroutine: Coroutine[Any, Any, None]) -> None:
    task = asyncio.create_task(coroutine)
    _background.add(task)
    task.add_done_callback(_background.discard)


def resume_jobs(booking_client: BookingClient) -> None:
    """Continue jobs that a restart interrupted."""
    with _session() as session:
        job_ids = list(session.scalars(select(BookingJobRow.id).where(BookingJobRow.status == JobStatus.RUNNING)))
    for job_id in job_ids:
        _spawn(run_job(job_id, booking_client=booking_client))


async def stop_background_jobs() -> None:
    tasks = list(_background)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
