"""Booking jobs: sending in chunks, throttling, room release, stop, restart and one job at a time."""

import asyncio
import datetime as dtm
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from httpx import AsyncClient

from src.clients.room_booking import (
    ApiError,
    BmpCreated,
    BmpDeleted,
    BmpExpectedPlacement,
    BmpRoomRelease,
    BmpRoomWindow,
    BmpStatus,
    BmpUpdated,
    BmpUpdateRequest,
)
from src.schedule_assistant.modules.bookings import jobs, service
from src.schedule_assistant.modules.bookings.client import BookingDTO
from src.schedule_assistant.modules.bookings.schemas import (
    BookingJobItem,
    JobItemState,
    JobKind,
    JobStatus,
    ReleaseState,
    RoomWindow,
)
from src.schedule_assistant.modules.schedule_config.repository import ScheduleConfigRepository
from tests.schedule_assistant.terms import TERM
from tests.schedule_assistant.test_booking_flow import MSK, _freeze_booking_now, _occurrence_courses, _seed

EXTRA = BookingDTO.model_validate(
    {
        "room_id": "107",
        "title": "Auto: Ghost course (lec)",
        "start": "2026-06-09T09:00:00+03:00",
        "end": "2026-06-09T10:30:00+03:00",
        "categories": ["Auto", "core", "BS", "Ghost course"],
        "outlook_booking_id": "extra-1",
        "room_response": "Accept",
        "can_cancel": True,
    }
)


@pytest.fixture(autouse=True)
def fast_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["test@test.com"])
    monkeypatch.setattr(jobs, "STOP_CHECK_S", 0.01)
    _freeze_booking_now(monkeypatch, dtm.datetime(2026, 6, 1, 12, 0, tzinfo=MSK))


def created(requests: list[dict[str, Any]]) -> list[BmpCreated]:
    return [BmpCreated(operation_id=r["operation_id"], booking_id=f"id-{r['operation_id']}") for r in requests]


def throttled(seconds: str) -> ApiError:
    return ApiError(503, "busy", response=httpx.Response(503, headers={"Retry-After": seconds}))


async def wait_job(client: AsyncClient, job_id: str) -> dict:
    body: dict = {}
    for _ in range(200):
        response = await client.get(f"/bookings/jobs/{job_id}")
        assert response.status_code == 200
        body = response.json()
        if body["status"] != "running":
            return body
        await asyncio.sleep(0.02)
    raise AssertionError(f"job {job_id} did not end: {body}")


async def slot_id(client: AsyncClient) -> str:
    review = (await client.get(f"{TERM}/bookings/review")).json()
    return review["programs"][0]["courses"][0]["components"][0]["slots"][0]["slot_id"]


@pytest.mark.asyncio
async def test_review_hides_room_booking_errors(authenticated_client, bookings_repo, mock_booking_client):
    _seed(bookings_repo, courses=_occurrence_courses())
    mock_booking_client.get_rooms.side_effect = ApiError(403, "private upstream details")
    response = await authenticated_client.get(f"{TERM}/bookings/review")
    assert response.status_code == 502
    assert response.json() == {"detail": "Room Booking request failed with status 403"}


@pytest.mark.asyncio
async def test_book_job_ends_when_outlook_has_the_bookings(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
) -> None:
    _seed(bookings_repo, courses=_occurrence_courses())
    mock_booking_client.get_all_bookings.return_value = []
    mock_booking_client.create_bookings.side_effect = created

    assert (await authenticated_client.get("/bookings/jobs/current")).json() is None
    response = await authenticated_client.post(
        f"{TERM}/bookings/jobs/book", json={"slot_ids": [await slot_id(authenticated_client)]}
    )
    assert response.status_code == 200
    job = await wait_job(authenticated_client, response.json()["job_id"])

    assert job["status"] == "done"
    assert job["created_by"] == "test@test.com"
    [item] = job["items"]
    assert item["state"] == "booked"
    assert item["answer"] == "waiting"
    assert item["release"] is None
    assert item["title"] == "Algorithms (lec)"
    assert job["counts"]["booked"] == 1
    assert job["total"] == 1
    [request] = mock_booking_client.create_bookings.await_args.args[0]
    assert request["room_id"] == "107"
    assert request["operation_id"] == f"sa.{job['job_id']}.0"
    assert item["booking_id"] == f"id-{request['operation_id']}"
    # Rooms answer minutes later: the job ends without polling them, the page follows up with /check.
    mock_booking_client.booking_status.assert_not_awaited()
    assert (await authenticated_client.get("/bookings/jobs/current")).json()["job_id"] == job["job_id"]


@pytest.mark.asyncio
async def test_check_follows_the_rooms_answers_after_the_job(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_booking_client.create_bookings.side_effect = created
    make_job("answers", 4, mock_booking_client=mock_booking_client)
    await wait_job(authenticated_client, "answers")
    answers = {"id-op-0": "Accept", "id-op-1": "Tentative", "id-op-2": "NoResponseReceived", "id-op-3": None}
    mock_booking_client.booking_status.side_effect = lambda ids: [
        BmpStatus(booking_id=booking_id, exists=answers[booking_id] is not None, room_response=answers[booking_id])
        for booking_id in ids
    ]

    checked = (await authenticated_client.post("/bookings/jobs/answers/check")).json()
    # A booking deleted since (e.g. by a later shortening of its series) leaves nothing to wait for.
    assert [item["answer"] for item in checked["items"]] == ["accepted", "pending_approval", "waiting", None]

    monkeypatch.setattr(jobs, "FOLLOW_UP", dtm.timedelta(0))
    late = (await authenticated_client.post("/bookings/jobs/answers/check")).json()
    assert [item["answer"] for item in late["items"]] == ["accepted", "pending_approval", "no_answer", None]
    # Only the booking that was still waiting is read again.
    assert mock_booking_client.booking_status.await_args.args == (["id-op-2"],)


@pytest.mark.asyncio
async def test_room_booking_failure_marks_items_and_job_ends(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
) -> None:
    _seed(bookings_repo, courses=_occurrence_courses())
    mock_booking_client.get_all_bookings.return_value = []
    mock_booking_client.create_bookings.side_effect = httpx.ReadTimeout("timed out")

    response = await authenticated_client.post(
        f"{TERM}/bookings/jobs/book", json={"slot_ids": [await slot_id(authenticated_client)]}
    )
    job = await wait_job(authenticated_client, response.json()["job_id"])

    assert job["status"] == "done"
    assert job["items"][0]["state"] == "error"
    assert job["items"][0]["sent_at"] is None
    assert "timed out" in job["items"][0]["error"]
    assert "Check the calendar" in job["items"][0]["error"]


def make_job(job_id: str, count: int, *, mock_booking_client: AsyncMock) -> None:
    items = [
        BookingJobItem(
            index=index,
            title=f"Item {index}",
            room_id="107",
            start=dtm.datetime(2026, 6, 8, 9, tzinfo=dtm.UTC),
            end=dtm.datetime(2026, 6, 8, 10, tzinfo=dtm.UTC),
            request={"operation_id": f"op-{index}", "room_id": "107"},
        )
        for index in range(count)
    ]
    jobs.create_job(job_id, JobKind.BOOK, items, "test@test.com", booking_client=mock_booking_client)


@pytest.mark.asyncio
async def test_stop_skips_queued_items_and_frees_the_next_job(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
) -> None:
    release = asyncio.Event()

    async def slow_create(requests: list[dict[str, Any]]) -> list[BmpCreated]:
        await release.wait()
        return created(requests)

    mock_booking_client.create_bookings.side_effect = slow_create
    make_job("first", jobs.SEND_CHUNK + 3, mock_booking_client=mock_booking_client)
    await asyncio.sleep(0.05)

    second = await authenticated_client.post(f"{TERM}/bookings/jobs/book", json={"slot_ids": ["any"]})
    assert second.status_code == 409
    stopped = await authenticated_client.post("/bookings/jobs/first/stop")
    assert stopped.json()["stop_requested"] is True
    release.set()
    job = await wait_job(authenticated_client, "first")

    assert job["status"] == "stopped"
    assert job["counts"]["sending"] == 0
    assert job["counts"]["booked"] == jobs.SEND_CHUNK
    assert job["counts"]["skipped"] == 3
    assert mock_booking_client.create_bookings.await_count == 1
    make_job("next", 1, mock_booking_client=mock_booking_client)
    assert (await wait_job(authenticated_client, "next"))["status"] == "done"


@pytest.mark.asyncio
async def test_review_in_progress_cannot_start_after_another_job_finishes(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
) -> None:
    _seed(bookings_repo, courses=_occurrence_courses())
    mock_booking_client.get_all_bookings.return_value = []
    mock_booking_client.create_bookings.side_effect = created
    payload = {"slot_ids": [await slot_id(authenticated_client)]}
    reading = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def read_auto_bookings(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            # This review captured an empty calendar, but the reply is delayed while another operator acts.
            reading.set()
            await release.wait()
        return []

    mock_booking_client.get_auto_bookings.side_effect = read_auto_bookings
    slow = asyncio.create_task(authenticated_client.post(f"{TERM}/bookings/jobs/book", json=payload))
    try:
        await asyncio.wait_for(reading.wait(), timeout=2)
        first = await authenticated_client.post(f"{TERM}/bookings/jobs/book", json=payload)
        assert first.status_code == 200
        assert (await wait_job(authenticated_client, first.json()["job_id"]))["status"] == "done"
    finally:
        release.set()
        delayed = await asyncio.wait_for(slow, timeout=2)
    assert delayed.status_code == 409
    assert mock_booking_client.create_bookings.await_count == 1


@pytest.mark.asyncio
async def test_restart_sends_the_interrupted_chunk_again(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(jobs, "_spawn", lambda coroutine: coroutine.close())
    make_job("interrupted", 2, mock_booking_client=mock_booking_client)
    job = jobs.get_job("interrupted")
    assert job is not None
    job.items[0].state = job.items[1].state = JobItemState.SENDING
    jobs._save(job)
    mock_booking_client.create_bookings.side_effect = created

    await jobs.run_job("interrupted", booking_client=mock_booking_client)

    done = jobs.get_job("interrupted")
    assert done is not None
    assert done.status == JobStatus.DONE
    assert [item.state for item in done.items] == ["booked", "booked"]
    sent = mock_booking_client.create_bookings.await_args.args[0]
    assert [request["operation_id"] for request in sent] == ["op-0", "op-1"]


@pytest.mark.asyncio
async def test_stop_after_restart_does_not_skip_or_resend_an_unconfirmed_write(
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(jobs, "_spawn", lambda coroutine: coroutine.close())
    make_job("interrupted-stop", 2, mock_booking_client=mock_booking_client)
    job = jobs.get_job("interrupted-stop")
    assert job is not None
    job.items[0].state = JobItemState.SENDING
    jobs._save(job)
    jobs.request_stop(job.job_id)

    await jobs.run_job(job.job_id, booking_client=mock_booking_client)

    stopped = jobs.get_job(job.job_id)
    assert stopped is not None
    assert stopped.status == JobStatus.STOPPED
    assert [item.state for item in stopped.items] == [JobItemState.ERROR, JobItemState.SKIPPED]
    mock_booking_client.create_bookings.assert_not_awaited()


@pytest.mark.asyncio
async def test_throttled_chunk_waits_for_exchange_and_is_sent_again(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
) -> None:
    replies: list[Any] = [throttled("1"), created]

    async def create(requests: list[dict[str, Any]]) -> list[BmpCreated]:
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply(requests)

    mock_booking_client.create_bookings.side_effect = create
    make_job("throttled", 2, mock_booking_client=mock_booking_client)
    paused: dict = {}
    for _ in range(100):
        paused = (await authenticated_client.get("/bookings/jobs/throttled")).json()
        if paused["paused_until"]:
            break
        await asyncio.sleep(0.01)

    assert paused["status"] == "running"
    assert paused["counts"]["queued"] == 2 and paused["counts"]["error"] == 0
    job = await wait_job(authenticated_client, "throttled")
    assert job["status"] == "done" and job["paused_until"] is None
    assert job["counts"]["booked"] == 2
    first, second = (call.args[0] for call in mock_booking_client.create_bookings.await_args_list)
    # Creating is idempotent by operation id, so the same chunk is sent again.
    assert [r["operation_id"] for r in first] == [r["operation_id"] for r in second] == ["op-0", "op-1"]


@pytest.mark.asyncio
async def test_stop_ends_a_paused_job_without_sending_more(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
) -> None:
    mock_booking_client.create_bookings.side_effect = throttled("300")
    make_job("paused", 3, mock_booking_client=mock_booking_client)
    for _ in range(100):
        if (await authenticated_client.get("/bookings/jobs/paused")).json()["paused_until"]:
            break
        await asyncio.sleep(0.01)

    await authenticated_client.post("/bookings/jobs/paused/stop")
    job = await wait_job(authenticated_client, "paused")

    assert job["status"] == "stopped" and job["paused_until"] is None
    assert job["counts"]["skipped"] == 3
    assert mock_booking_client.create_bookings.await_count == 1


def make_update_job(job_id: str, *, mock_booking_client: AsyncMock) -> None:
    later = dtm.timedelta(days=60)
    hour = dtm.timedelta(hours=1)
    now = dtm.datetime.now(dtm.UTC).replace(microsecond=0)
    items = [
        BookingJobItem(
            index=index,
            title=f"Item {index}",
            room_id="210",
            start=now + later,
            end=now + later + dtm.timedelta(hours=1),
            request=BmpUpdateRequest(
                booking_id=f"b-{index}",
                expected=BmpExpectedPlacement(room_id="107", start=now + later, end=now + later + hour),
                room_id="210",
                start=now + later,
                end=now + later + hour,
            ).model_dump(mode="json"),
            vacated=[
                RoomWindow(room_id="107", start=now + later + offset, end=now + later + offset + dtm.timedelta(hours=1))
                for offset in (dtm.timedelta(0), dtm.timedelta(weeks=1))[: index + 1]
            ],
        )
        for index in range(2)
    ]
    jobs.create_job(job_id, JobKind.UPDATE, items, "test@test.com", booking_client=mock_booking_client)


@pytest.mark.asyncio
async def test_release_check_reads_the_vacated_room_times(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_booking_client.update_bookings.side_effect = lambda requests: [
        BmpUpdated(booking_id=request.booking_id, updated=True) for request in requests
    ]
    make_update_job("moved", mock_booking_client=mock_booking_client)
    job = await wait_job(authenticated_client, "moved")
    assert [item["release"] for item in job["items"]] == ["pending", "pending"]
    assert [item["answer"] for item in job["items"]] == ["waiting", "waiting"]
    mock_booking_client.booking_status.side_effect = lambda ids: [
        BmpStatus(booking_id=booking_id, exists=True, room_response="Accept") for booking_id in ids
    ]

    def release(windows: list[BmpRoomWindow]) -> list[BmpRoomRelease]:
        # The room has applied the first change only: the second item's second week is still busy.
        return [
            BmpRoomRelease(**window.model_dump(), released=index == 0 or window.start == windows[0].start)
            for index, window in enumerate(windows)
        ]

    mock_booking_client.room_release.side_effect = release
    checked = (await authenticated_client.post("/bookings/jobs/moved/check")).json()
    assert [item["release"] for item in checked["items"]] == ["released", "pending"]
    assert [item["answer"] for item in checked["items"]] == ["accepted", "accepted"]
    assert len(checked["items"][1]["held"]) == 1
    [windows] = mock_booking_client.room_release.await_args.args
    assert len(windows) == 2, "the same room time is checked once"

    monkeypatch.setattr(jobs, "FOLLOW_UP", dtm.timedelta(0))
    held = (await authenticated_client.post("/bookings/jobs/moved/check")).json()
    assert [item["release"] for item in held["items"]] == ["released", "held"]
    [windows] = mock_booking_client.room_release.await_args.args
    assert len(windows) == 2, "a released item is not checked again"

    mock_booking_client.room_release.side_effect = throttled("60")
    busy = await authenticated_client.post("/bookings/jobs/moved/check")
    assert busy.status_code == 503
    assert (await authenticated_client.post("/bookings/jobs/missing/check")).status_code == 404


@pytest.mark.asyncio
async def test_cancel_job_deletes_extra_series(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "utcnow", lambda: dtm.datetime(2026, 6, 1, 12, 0, tzinfo=MSK))
    _seed(bookings_repo, courses=_occurrence_courses())
    mock_booking_client.get_all_bookings.return_value = []
    mock_booking_client.get_auto_bookings.return_value = [EXTRA]
    mock_booking_client.delete_bookings.side_effect = lambda requests: [
        BmpDeleted(booking_id=request.booking_id, deleted=True) for request in requests
    ]
    review = (await authenticated_client.get(f"{TERM}/bookings/review")).json()
    extra_id = review["extra_auto_bookings"][0]["extra_id"]

    response = await authenticated_client.post(f"{TERM}/bookings/jobs/cancel", json={"extra_ids": [extra_id]})
    assert response.status_code == 200
    job = await wait_job(authenticated_client, response.json()["job_id"])

    assert job["kind"] == "cancel"
    assert job["status"] == "done"
    assert job["items"][0]["state"] == "cancelled"
    assert job["items"][0]["release"] == ReleaseState.PENDING
    assert job["items"][0]["vacated"] == [
        {"room_id": "107", "start": "2026-06-09T09:00:00+03:00", "end": "2026-06-09T10:30:00+03:00"}
    ]
    [request] = mock_booking_client.delete_bookings.await_args.args[0]
    assert request.booking_id == "extra-1"
    assert request.occurrence_start is None
