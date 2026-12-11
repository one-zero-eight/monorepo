import datetime as dtm
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient

from src.clients.room_booking import BmpBooking, BmpModifiedOccurrence, BmpUpdated
from src.schedule_assistant.modules.bookings.client import BookingDTO, auto_booking_dtos
from src.schedule_assistant.modules.bookings.review import build_review_index, collect_booking_payloads
from src.schedule_assistant.modules.bookings.schemas import ReviewKind
from src.schedule_assistant.modules.issues.booking_slots import build_bookable_slots
from src.schedule_assistant.modules.schedule_config.repository import ScheduleConfigRepository
from tests.schedule_assistant.terms import TERM
from tests.schedule_assistant.test_booking_flow import (
    MSK,
    _freeze_booking_now,
    _occurrence_courses,
    _sections,
    _seed,
    _term,
)
from tests.schedule_assistant.test_booking_jobs import wait_job
from tests.schedule_assistant.test_booking_recurrence_coverage import as_dto, zubkova_slots

BEFORE = dtm.datetime(2026, 9, 1, tzinfo=MSK)
DURING = dtm.datetime(2026, 9, 14, tzinfo=MSK)


def _existing(payload: dict, **overrides) -> BookingDTO:
    data = {
        **payload,
        "title": f"Auto: {payload['title']}",
        "outlook_booking_id": "existing",
        "room_response": "Accept",
        "can_cancel": True,
        "recurrence_complete": True,
        **overrides,
    }
    return as_dto(data) if isinstance(data.get("recurrence"), dict) else BookingDTO.model_validate(data)


def test_earlier_semester_end_keeps_matching_dates_and_offers_one_update() -> None:
    slot = zubkova_slots()[0]
    actual = _existing(slot.payload, recurrence={**slot.payload["recurrence"], "until_date": "2026-10-02"})
    review = build_review_index([slot], auto_bookings=[actual], existing_bookings=[], now=DURING)
    [plan] = review.updates.values()
    assert plan.request.booking_id == "existing"
    assert plan.request.recurrence is not None
    assert plan.request.recurrence.until_date.isoformat() == "2026-09-25"
    assert not plan.added_times
    assert review.slots[slot.slot_id].review_kind == ReviewKind.UPDATE
    assert review.tree.extra_auto_bookings == []
    assert collect_booking_payloads(review, [slot.slot_id], {}) == []


def _with_edited_date(actual: BookingDTO, room_id: str = "210") -> list[BookingDTO]:
    """The series as BMP lists it after one date was moved to another room."""
    edited = dtm.datetime(2026, 9, 18, 12, 40, tzinfo=MSK)
    saved = BmpBooking(
        booking_id="existing",
        uid="series-uid",
        operation_id="sa.1",
        participant_emails=[],
        room_id=str(actual.room_id),
        title=actual.title,
        start=actual.start_time,
        end=actual.end_time,
        categories=actual.categories or [],
        recurrence=actual.recurrence,
        room_response="Accept",
        deleted_occurrences=[],
        modified_occurrences=[
            BmpModifiedOccurrence(
                booking_id="edited",
                participant_emails=[],
                original_start=edited,
                room_id=room_id,
                start=edited,
                end=edited + dtm.timedelta(minutes=90),
                room_response="Accept",
            )
        ],
    )
    return auto_booking_dtos(saved)


def test_series_with_an_edited_date_is_only_shortened() -> None:
    slot = zubkova_slots()[0]
    actual = _existing(slot.payload, recurrence={**slot.payload["recurrence"], "until_date": "2026-10-02"})
    review = build_review_index([slot], auto_bookings=_with_edited_date(actual), existing_bookings=[], now=DURING)

    [plan] = review.updates.values()
    assert (plan.request.booking_id, plan.request.occurrence_start) == ("existing", None)
    assert plan.request.recurrence is not None
    assert plan.request.recurrence.until_date.isoformat() == "2026-09-25"
    assert not plan.added_times
    assert [start.date().isoformat() for start, _ in plan.old_times - plan.times] == ["2026-10-02"]

    moved = replace(slot, payload={**slot.payload, "room_id": "211"})
    blocked = build_review_index([moved], auto_bookings=_with_edited_date(actual), existing_bookings=[], now=BEFORE)
    assert not blocked.updates


def test_edit_uses_an_existing_booking_only_with_a_unique_match() -> None:
    slot = zubkova_slots()[0]
    moved = replace(slot, payload={**slot.payload, "room_id": "210"})
    actual = _existing(slot.payload)
    review = build_review_index([moved], auto_bookings=[actual], existing_bookings=[], now=BEFORE)
    [plan] = review.updates.values()
    assert plan.request.room_id == "210"
    assert plan.request.expected.room_id == "209"
    assert len(plan.added_times) == 3

    second = actual.model_copy(update={"outlook_booking_id": "ambiguous"})
    ambiguous = build_review_index([moved], auto_bookings=[actual, second], existing_bookings=[], now=BEFORE)
    assert not ambiguous.updates
    assert ambiguous.slots[slot.slot_id].review_kind == ReviewKind.UNKNOWN
    assert collect_booking_payloads(ambiguous, [slot.slot_id], {}) == []


def test_move_of_ongoing_series_targets_only_the_remaining_occurrences() -> None:
    slot = zubkova_slots()[0]
    moved = replace(slot, payload={**slot.payload, "room_id": "210"})
    actual = _existing(slot.payload)
    review = build_review_index([moved], auto_bookings=[actual], existing_bookings=[], now=DURING)
    assert sorted(
        plan.request.occurrence_start.day for plan in review.updates.values() if plan.request.occurrence_start
    ) == [18, 25]
    assert {plan.request.booking_id for plan in review.updates.values()} == {"existing"}
    assert all(plan.request.recurrence is None for plan in review.updates.values())
    assert review.tree.extra_auto_bookings == []


def test_an_occurrence_override_moves_one_date_and_the_new_room_is_covered() -> None:
    slot = zubkova_slots()[0]
    actual = _existing(slot.payload)
    source_start = dtm.datetime(2026, 9, 18, 12, 40, tzinfo=MSK)
    source_end = dtm.datetime(2026, 9, 18, 14, 10, tzinfo=MSK)
    target_start, target_end = (
        source_start + dtm.timedelta(days=1, hours=1),
        source_end + dtm.timedelta(days=1, hours=1),
    )
    moved = replace(
        slot,
        slot_id="override",
        previous_placement=("209", source_start, source_end),
        payload={
            **slot.payload,
            "room_id": "210",
            "start": target_start.isoformat(),
            "end": target_end.isoformat(),
            "recurrence": None,
        },
    )
    review = build_review_index([moved], auto_bookings=[actual], existing_bookings=[], now=DURING)
    [plan] = review.updates.values()
    assert plan.request.occurrence_start == source_start
    assert (plan.request.start, plan.request.room_id) == (target_start, "210")

    saved = BmpBooking(
        booking_id="existing",
        uid="series-uid",
        operation_id="sa.1",
        participant_emails=[],
        room_id="209",
        title=actual.title,
        start=actual.start_time,
        end=actual.end_time,
        categories=actual.categories or [],
        recurrence=actual.recurrence,
        room_response="Accept",
        deleted_occurrences=[],
        modified_occurrences=[
            BmpModifiedOccurrence(
                booking_id="modified",
                participant_emails=[],
                original_start=source_start,
                room_id="210",
                start=target_start,
                end=target_end,
                room_response="Accept",
            ),
        ],
    )
    final = build_review_index([moved], auto_bookings=auto_booking_dtos(saved), existing_bookings=[], now=DURING)
    assert final.slots[moved.slot_id].review_kind == ReviewKind.BOOKED
    assert final.slots[moved.slot_id].coverage.bookings[0]["outlook_booking_id"] == "modified"
    assert not final.updates


@pytest.mark.asyncio
async def test_update_job_checks_new_room_and_never_creates_a_second_booking(
    authenticated_client: AsyncClient,
    bookings_repo: ScheduleConfigRepository,
    mock_booking_client: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["test@test.com"])
    _freeze_booking_now(monkeypatch, dtm.datetime(2026, 6, 1, tzinfo=MSK))
    monkeypatch.setattr(
        "src.schedule_assistant.modules.bookings.review.utcnow", lambda: dtm.datetime(2026, 6, 1, tzinfo=MSK)
    )
    _seed(bookings_repo, courses=_occurrence_courses())
    [slot] = build_bookable_slots(_occurrence_courses(), _sections(), _term(), {"107"})
    mock_booking_client.get_auto_bookings.return_value = [
        _existing(slot.payload, room_id="210", start="2026-06-07T10:00:00+03:00", end="2026-06-07T11:30:00+03:00")
    ]
    mock_booking_client.get_all_bookings.return_value = []
    mock_booking_client.update_bookings.return_value = [BmpUpdated(booking_id="existing", updated=True)]
    review = await authenticated_client.get(f"{TERM}/bookings/review")
    assert review.status_code == 200
    [update] = review.json()["updates"]
    response = await authenticated_client.post(
        f"{TERM}/bookings/jobs/update", json={"update_ids": [update["update_id"]]}
    )
    assert response.status_code == 200, response.text
    job = await wait_job(authenticated_client, response.json()["job_id"])
    assert job["kind"] == "update" and job["counts"]["updated"] == 1
    [sent] = mock_booking_client.update_bookings.await_args.args[0]
    assert (sent.booking_id, sent.expected.room_id, sent.room_id) == ("existing", "210", "107")
    assert mock_booking_client.get_all_bookings.await_args.kwargs == {"room_ids": ["107"]}
    mock_booking_client.create_bookings.assert_not_awaited()
    mock_booking_client.delete_bookings.assert_not_awaited()

    mock_booking_client.get_all_bookings.return_value = [
        BookingDTO.model_validate(
            {"title": "Other booking", "room_id": "107", "start": slot.payload["start"], "end": slot.payload["end"]}
        )
    ]
    blocked = await authenticated_client.post(
        f"{TERM}/bookings/jobs/update", json={"update_ids": [update["update_id"]]}
    )
    assert blocked.status_code == 409 and "busy" in blocked.json()["detail"]
    assert mock_booking_client.update_bookings.await_count == 1
