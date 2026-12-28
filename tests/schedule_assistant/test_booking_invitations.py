import datetime as dtm
from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient

from src.clients.room_booking import BmpCreated, BmpUpdated
from src.schedule_assistant.modules.schedule_config.repository import ScheduleConfigRepository
from src.schedule_assistant.modules.schedule_config.schemas import (
    CoursesConfig,
    InstructorConfig,
    WeeklyPatternSlotEdit,
)
from tests.schedule_assistant.terms import TERM
from tests.schedule_assistant.test_booking_flow import (
    MSK,
    _booking,
    _freeze_booking_now,
    _occurrence_courses,
    _seed,
    _weekly_courses,
)
from tests.schedule_assistant.test_booking_jobs import created, throttled, wait_job


@pytest.fixture(autouse=True)
def invitation_setup(
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["test@test.com"])
    _freeze_booking_now(monkeypatch, dtm.datetime(2026, 6, 1, 12, 0, tzinfo=MSK))
    monkeypatch.setattr(
        "src.schedule_assistant.modules.bookings.review.utcnow", lambda: dtm.datetime(2026, 6, 1, 12, 0, tzinfo=MSK)
    )
    bookings_repo.set_instructors(
        InstructorConfig(
            instructors=[
                InstructorConfig.Instructor(id="alice", email=" Teacher@EXAMPLE.test "),
                InstructorConfig.Instructor(id="bob", email="bob@example.test"),
                InstructorConfig.Instructor(id="carol", email="carol@example.test"),
                InstructorConfig.Instructor(id="missing-email"),
                InstructorConfig.Instructor(id="blank-email", email="  "),
                InstructorConfig.Instructor(id="not-assigned", email="not-assigned@example.test"),
            ]
        )
    )
    mock_booking_client.get_all_bookings.return_value = []
    mock_booking_client.create_bookings.side_effect = created


def occurrence_courses(instructor: str | list[str] | None) -> CoursesConfig:
    courses = _occurrence_courses()
    sessions = courses.courses[0].components[0].sessions
    assert sessions is not None
    occurrences = sessions[0].dates_pattern
    assert occurrences is not None
    occurrences[0].instructor = instructor
    return courses


def weekly_courses(instructor: str | list[str], edits: list[WeeklyPatternSlotEdit] | None = None) -> CoursesConfig:
    courses = _weekly_courses()
    sessions = courses.courses[0].components[0].sessions
    assert sessions is not None
    patterns = sessions[0].weekly_pattern
    assert patterns is not None
    patterns[0].instructor = instructor
    patterns[0].edits = edits
    return courses


async def review_slots(client: AsyncClient) -> list[dict[str, Any]]:
    response = await client.get(f"{TERM}/bookings/review")
    assert response.status_code == 200
    return [
        slot
        for program in response.json()["programs"]
        for course in program["courses"]
        for component in course["components"]
        for slot in component["slots"]
    ]


async def book_slots(
    client: AsyncClient, slots: list[dict[str, Any]], *, conflict_modes: dict[str, str] | None = None
) -> dict[str, Any]:
    response = await client.post(
        f"{TERM}/bookings/jobs/book",
        json={"slot_ids": [slot["slot_id"] for slot in slots], "conflict_modes": conflict_modes or {}},
    )
    assert response.status_code == 200
    job = await wait_job(client, response.json()["job_id"])
    assert job["status"] == "done" and job["counts"]["error"] == 0
    return job


@pytest.mark.parametrize(
    ("instructor", "expected_emails"),
    [
        (None, []),
        ([], []),
        ("alice", ["Teacher@EXAMPLE.test"]),
        (["alice", "bob"], ["Teacher@EXAMPLE.test", "bob@example.test"]),
        (["bob", "alice"], ["bob@example.test", "Teacher@EXAMPLE.test"]),
        (["alice", "alice"], ["Teacher@EXAMPLE.test"]),
        (["missing-email", "blank-email"], []),
        (["alice", "missing-email", "bob"], ["Teacher@EXAMPLE.test", "bob@example.test"]),
    ],
)
@pytest.mark.asyncio
async def test_creation_defers_known_instructors_to_invitation_review(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
    instructor: str | list[str] | None,
    expected_emails: list[str],
) -> None:
    _seed(bookings_repo, courses=occurrence_courses(instructor))

    job = await book_slots(authenticated_client, await review_slots(authenticated_client))

    assert job["counts"]["booked"] == 1
    mock_booking_client.create_bookings.assert_awaited_once()
    [request] = mock_booking_client.create_bookings.await_args.args[0]
    assert request["participant_emails"] == []
    assert job["items"][0]["request"]["participant_emails"] == []
    mock_booking_client.get_auto_bookings.return_value = [
        _booking(
            title="Auto: Algorithms (lec)", start=request["start"], end=request["end"], outlook_booking_id="created"
        )
    ]
    review = (await authenticated_client.get(f"{TERM}/bookings/review")).json()
    assert review["updates"] == []
    assert len(review["invitations"]) == int(bool(expected_emails))
    if expected_emails:
        assert review["invitations"][0]["after"].endswith(", ".join(expected_emails))
    mock_booking_client.update_bookings.assert_not_awaited()


@pytest.mark.asyncio
async def test_weekly_series_defers_regular_and_replacement_invitations(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
) -> None:
    _seed(
        bookings_repo,
        courses=weekly_courses(
            "alice",
            edits=[
                WeeklyPatternSlotEdit(select_week=dtm.date(2026, 6, 15), instructor=["bob", "carol"]),
                WeeklyPatternSlotEdit(select_week=dtm.date(2026, 6, 22), instructor=[]),
            ],
        ),
    )

    job = await book_slots(authenticated_client, await review_slots(authenticated_client))

    assert job["counts"]["booked"] == 4
    mock_booking_client.create_bookings.assert_awaited_once()
    requests = mock_booking_client.create_bookings.await_args.args[0]
    edited = {request["start"][:10]: request for request in requests if not request.get("recurrence")}
    assert edited["2026-06-15"]["participant_emails"] == []
    assert edited["2026-06-22"]["participant_emails"] == []
    regular = [request for request in requests if request.get("recurrence")]
    assert len(regular) == 2
    assert all(request["participant_emails"] == [] for request in regular)


@pytest.mark.asyncio
async def test_splitting_a_series_around_conflicts_defers_invitations(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
) -> None:
    _seed(bookings_repo, courses=weekly_courses("alice"))
    mock_booking_client.get_all_bookings.return_value = [
        _booking(title="Other event", start="2026-06-15T14:20:00+03:00", end="2026-06-15T15:50:00+03:00")
    ]
    [slot] = await review_slots(authenticated_client)

    job = await book_slots(authenticated_client, [slot], conflict_modes={slot["slot_id"]: "split"})

    assert job["counts"]["booked"] == 2
    [requests] = mock_booking_client.create_bookings.await_args.args
    assert len(requests) == 2
    assert all(request["participant_emails"] == [] for request in requests)
    assert all(
        not (request["recurrence"]["start_date"] <= "2026-06-15" <= request["recurrence"]["until_date"])
        for request in requests
    )


@pytest.mark.asyncio
async def test_retries_keep_empty_invitees_and_operation_ids_after_roster_changes(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
) -> None:
    _seed(bookings_repo, courses=occurrence_courses("alice"))
    attempts = 0

    async def create(requests: list[dict[str, Any]]) -> list[BmpCreated]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            roster = bookings_repo.get_instructors()
            instructor = next(instructor for instructor in roster.instructors if instructor.id == "alice")
            instructor.email = "changed@example.test"
            bookings_repo.set_instructors(roster)
            raise throttled("0")
        return created(requests)

    mock_booking_client.create_bookings.side_effect = create

    job = await book_slots(authenticated_client, await review_slots(authenticated_client))

    assert job["counts"]["booked"] == 1
    assert mock_booking_client.create_bookings.await_count == 2
    first, second = (call.args[0][0] for call in mock_booking_client.create_bookings.await_args_list)
    assert first["participant_emails"] == second["participant_emails"] == []
    assert first["operation_id"] == second["operation_id"]
    assert job["items"][0]["request"]["participant_emails"] == []


@pytest.mark.asyncio
async def test_already_booked_meetings_do_not_trigger_new_invitations(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
) -> None:
    _seed(bookings_repo, courses=occurrence_courses("alice"))
    mock_booking_client.get_auto_bookings.return_value = [
        _booking(
            title="Auto: Algorithms (lec)",
            start="2026-06-08T14:20:00+03:00",
            end="2026-06-08T15:50:00+03:00",
            outlook_booking_id="existing-booking",
        )
    ]
    slots = await review_slots(authenticated_client)
    assert slots[0]["review_kind"] == "booked"

    response = await authenticated_client.post(f"{TERM}/bookings/jobs/book", json={"slot_ids": [slots[0]["slot_id"]]})

    assert response.status_code == 400
    mock_booking_client.create_bookings.assert_not_awaited()
    mock_booking_client.update_bookings.assert_not_awaited()


@pytest.mark.asyncio
async def test_existing_booking_invitations_are_applied_through_the_update_job(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
) -> None:
    _seed(bookings_repo, courses=occurrence_courses("alice"))
    actual = _booking(
        title="Auto: Algorithms (lec)",
        start="2026-06-08T14:20:00+03:00",
        end="2026-06-08T15:50:00+03:00",
        outlook_booking_id="existing-booking",
    )
    mock_booking_client.get_auto_bookings.return_value = [actual]
    mock_booking_client.update_bookings.return_value = [BmpUpdated(booking_id="existing-booking", updated=True)]
    review = (await authenticated_client.get(f"{TERM}/bookings/review")).json()
    [update] = review["invitations"]
    assert "Приглашённые: нет" in update["before"] and "Teacher@EXAMPLE.test" in update["after"]
    mock_booking_client.update_bookings.assert_not_awaited()

    response = await authenticated_client.post(
        f"{TERM}/bookings/jobs/update", json={"update_ids": [update["update_id"]]}
    )

    assert response.status_code == 200
    job = await wait_job(authenticated_client, response.json()["job_id"])
    assert job["counts"]["updated"] == 1 and job["items"][0]["vacated"] == []
    [sent] = mock_booking_client.update_bookings.await_args.args[0]
    assert sent.booking_id == "existing-booking" and sent.participant_emails == ["Teacher@EXAMPLE.test"]
    assert sent.expected.participant_emails == []
    assert (
        mock_booking_client.get_all_bookings.await_count == 2
    )  # Review and its revalidation, no room rebooking probe.
    mock_booking_client.create_bookings.assert_not_awaited()
    mock_booking_client.delete_bookings.assert_not_awaited()

    actual.participant_emails = ["Teacher@EXAMPLE.test"]
    refreshed = (await authenticated_client.get(f"{TERM}/bookings/review")).json()
    assert refreshed["invitations"] == []
    repeated = await authenticated_client.post(
        f"{TERM}/bookings/jobs/update", json={"update_ids": [update["update_id"]]}
    )
    assert repeated.status_code == 409
    mock_booking_client.update_bookings.assert_awaited_once()


@pytest.mark.asyncio
async def test_changing_invitees_invalidates_a_previously_confirmed_update(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
) -> None:
    _seed(bookings_repo, courses=occurrence_courses("alice"))
    mock_booking_client.get_auto_bookings.return_value = [
        _booking(
            title="Auto: Algorithms (lec)",
            start="2026-06-08T14:20:00+03:00",
            end="2026-06-08T15:50:00+03:00",
            outlook_booking_id="existing-booking",
        )
    ]
    [update] = (await authenticated_client.get(f"{TERM}/bookings/review")).json()["invitations"]
    roster = bookings_repo.get_instructors()
    instructor = next(instructor for instructor in roster.instructors if instructor.id == "alice")
    instructor.email = "changed@example.test"
    bookings_repo.set_instructors(roster)

    response = await authenticated_client.post(
        f"{TERM}/bookings/jobs/update", json={"update_ids": [update["update_id"]]}
    )

    assert response.status_code == 409
    mock_booking_client.update_bookings.assert_not_awaited()
