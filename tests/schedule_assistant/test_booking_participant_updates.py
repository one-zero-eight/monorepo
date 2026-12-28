import datetime as dtm
from dataclasses import replace

from src.clients.room_booking import BmpBooking, BmpModifiedOccurrence
from src.schedule_assistant.modules.bookings.client import auto_booking_dtos
from src.schedule_assistant.modules.bookings.review import build_review_index
from src.schedule_assistant.modules.bookings.schemas import ReviewKind
from src.schedule_assistant.modules.issues.booking_slots import build_bookable_slots
from tests.schedule_assistant.test_booking_flow import _occurrence_courses, _sections, _term
from tests.schedule_assistant.test_booking_recurrence_coverage import zubkova_slots
from tests.schedule_assistant.test_booking_updates import BEFORE, DURING, _existing, _with_edited_date

TEACHER = "teacher@example.test"


def one_off():
    [slot] = build_bookable_slots(_occurrence_courses(), _sections(), _term(), {"107"})
    return replace(slot, payload={**slot.payload, "participant_emails": [TEACHER]})


def test_matching_booking_without_invitations_is_an_update_not_a_new_booking() -> None:
    slot = one_off()
    actual = _existing(slot.payload, participant_emails=[])
    review = build_review_index(
        [slot], auto_bookings=[actual], existing_bookings=[], now=actual.start_time - dtm.timedelta(days=1)
    )

    [plan] = review.updates.values()
    assert plan.request.booking_id == "existing"
    assert plan.request.participant_emails == [TEACHER]
    assert plan.request.expected.participant_emails == []
    assert (plan.request.start, plan.request.end, plan.request.room_id) == (
        actual.start_time,
        actual.end_time,
        actual.room_id,
    )
    assert plan.added_times == set() and plan.old_times == plan.times
    assert "Приглашённые: нет" in plan.review.before
    assert TEACHER in plan.review.after
    assert review.slots[slot.slot_id].review_kind == ReviewKind.BOOKED
    assert review.tree.invitations == [plan.review]
    assert review.tree.updates == []


def test_room_change_preserves_existing_invitees() -> None:
    slot = one_off()
    actual = _existing(slot.payload, room_id="210", participant_emails=["previous@example.test"])
    review = build_review_index(
        [slot], auto_bookings=[actual], existing_bookings=[], now=actual.start_time - dtm.timedelta(days=1)
    )
    [plan] = review.updates.values()
    assert plan.request.participant_emails is None
    assert review.tree.updates == [plan.review]
    assert review.tree.invitations == []


def test_removing_an_invitee_is_visible_in_the_preview() -> None:
    slot = one_off()
    slot = replace(slot, payload={**slot.payload, "participant_emails": []})
    actual = _existing(slot.payload, participant_emails=[TEACHER])
    review = build_review_index(
        [slot], auto_bookings=[actual], existing_bookings=[], now=actual.start_time - dtm.timedelta(days=1)
    )

    [plan] = review.updates.values()
    assert plan.request.participant_emails == []
    assert plan.request.expected.participant_emails == [TEACHER]
    assert TEACHER in plan.review.before and "Приглашённые: нет" in plan.review.after


def test_same_invited_people_do_not_generate_updates_for_order_or_case() -> None:
    slot = one_off()
    slot = replace(slot, payload={**slot.payload, "participant_emails": [TEACHER, "other@example.test"]})
    actual = _existing(slot.payload, participant_emails=["OTHER@example.test", TEACHER.upper()])
    review = build_review_index(
        [slot], auto_bookings=[actual], existing_bookings=[], now=actual.start_time - dtm.timedelta(days=1)
    )

    assert not review.updates
    assert review.slots[slot.slot_id].review_kind == ReviewKind.BOOKED


def test_confirmation_identity_ignores_participant_order_and_case() -> None:
    slot = one_off()
    actual = _existing(slot.payload, participant_emails=["previous@example.test", "other@example.test"])
    reordered = actual.model_copy(update={"participant_emails": ["OTHER@example.test", "Previous@EXAMPLE.test"]})
    now = actual.start_time - dtm.timedelta(days=1)
    first = build_review_index([slot], auto_bookings=[actual], existing_bookings=[], now=now)
    second = build_review_index([slot], auto_bookings=[reordered], existing_bookings=[], now=now)

    assert set(first.updates) == set(second.updates)


def test_equivalent_invitee_lists_for_shared_meetings_do_not_conflict() -> None:
    slot = one_off()
    other = replace(slot, slot_id="other", payload={**slot.payload, "participant_emails": [TEACHER.upper()]})
    actual = _existing(slot.payload, participant_emails=[])
    review = build_review_index(
        [slot, other], auto_bookings=[actual], existing_bookings=[], now=actual.start_time - dtm.timedelta(days=1)
    )

    assert len(review.updates) == 1
    assert all(row.review_kind != ReviewKind.UNKNOWN for row in review.slots.values())


def test_complete_future_series_is_invited_with_one_master_update() -> None:
    slot = zubkova_slots()[0]
    slot = replace(slot, payload={**slot.payload, "participant_emails": [TEACHER]})
    actual = _existing(slot.payload, participant_emails=[])
    review = build_review_index([slot], auto_bookings=[actual], existing_bookings=[], now=BEFORE)

    [plan] = review.updates.values()
    assert plan.request.booking_id == "existing" and plan.request.occurrence_start is None
    assert plan.request.recurrence is not None
    assert plan.request.participant_emails == [TEACHER]
    assert not plan.added_times


def test_series_that_started_already_invites_only_future_occurrences() -> None:
    slot = zubkova_slots()[0]
    slot = replace(slot, payload={**slot.payload, "participant_emails": [TEACHER]})
    actual = _existing(slot.payload, participant_emails=[])
    review = build_review_index([slot], auto_bookings=[actual], existing_bookings=[], now=DURING)

    plans = list(review.updates.values())
    assert len(plans) == 2
    assert {
        plan.request.occurrence_start.date().isoformat() for plan in plans if plan.request.occurrence_start is not None
    } == {"2026-09-18", "2026-09-25"}
    assert all(plan.request.recurrence is None and plan.request.participant_emails == [TEACHER] for plan in plans)
    assert all(plan.request.start >= DURING and not plan.added_times for plan in plans)


def test_inviting_one_date_of_a_series_does_not_invite_the_whole_series() -> None:
    slot = zubkova_slots()[0]
    actual = _existing(slot.payload, participant_emails=[])
    start = actual.start_time + dtm.timedelta(weeks=1)
    target = replace(
        slot,
        payload={
            **slot.payload,
            "start": start.isoformat(),
            "end": (start + (actual.end_time - actual.start_time)).isoformat(),
            "recurrence": None,
            "participant_emails": [TEACHER],
        },
    )
    review = build_review_index([target], auto_bookings=[actual], existing_bookings=[], now=BEFORE)

    [plan] = review.updates.values()
    assert plan.request.occurrence_start == start
    assert plan.request.recurrence is None and plan.request.participant_emails == [TEACHER]
    assert plan.request.start == start


def test_series_exceptions_keep_their_own_invitation_snapshots() -> None:
    slot = zubkova_slots()[0]
    slot = replace(slot, payload={**slot.payload, "participant_emails": [TEACHER]})
    actual = _existing(slot.payload, participant_emails=[])
    bookings = _with_edited_date(actual, room_id=str(actual.room_id))
    bookings[1].participant_emails = ["previous@example.test"]
    review = build_review_index([slot], auto_bookings=bookings, existing_bookings=[], now=BEFORE)

    plans = list(review.updates.values())
    assert len(plans) == 3
    assert all(plan.request.occurrence_start is not None and plan.request.recurrence is None for plan in plans)
    edited = next(plan for plan in plans if plan.request.occurrence_start == bookings[1].occurrence_original_start)
    assert edited.request.expected.participant_emails == ["previous@example.test"]
    assert edited.request.participant_emails == [TEACHER]


def test_duplicate_existing_bookings_are_not_invited_by_guessing() -> None:
    slot = one_off()
    actual = _existing(slot.payload, participant_emails=[])
    duplicate = actual.model_copy(update={"outlook_booking_id": "duplicate"})
    review = build_review_index(
        [slot], auto_bookings=[actual, duplicate], existing_bookings=[], now=actual.start_time - dtm.timedelta(days=1)
    )

    assert not review.updates
    assert review.slots[slot.slot_id].review_kind == ReviewKind.UNKNOWN


def test_duplicate_bookings_with_matching_invitees_do_not_introduce_an_invitation_change() -> None:
    slot = one_off()
    actual = _existing(slot.payload, participant_emails=[TEACHER])
    duplicate = actual.model_copy(update={"outlook_booking_id": "duplicate"})
    review = build_review_index(
        [slot], auto_bookings=[actual, duplicate], existing_bookings=[], now=actual.start_time - dtm.timedelta(days=1)
    )

    assert not review.updates
    assert review.slots[slot.slot_id].review_kind == ReviewKind.BOOKED


def test_conflicting_invitee_lists_for_the_same_meeting_are_not_applied() -> None:
    slot = one_off()
    other = replace(slot, slot_id="other", payload={**slot.payload, "participant_emails": ["other@example.test"]})
    actual = _existing(slot.payload, participant_emails=[])
    review = build_review_index(
        [slot, other], auto_bookings=[actual], existing_bookings=[], now=actual.start_time - dtm.timedelta(days=1)
    )

    assert not review.updates
    assert all(row.review_kind == ReviewKind.UNKNOWN for row in review.slots.values())


def test_updated_listing_keeps_modified_occurrence_participants_separate() -> None:
    slot = zubkova_slots()[0]
    actual = _existing(slot.payload, participant_emails=[])
    original_start = actual.start_time + dtm.timedelta(weeks=1)
    saved = BmpBooking(
        booking_id="master",
        uid="series-uid",
        operation_id="sa.1",
        room_id=str(actual.room_id),
        title=actual.title,
        start=actual.start_time,
        end=actual.end_time,
        categories=actual.categories or [],
        recurrence=actual.recurrence,
        deleted_occurrences=[],
        room_response="Accept",
        participant_emails=[TEACHER],
        modified_occurrences=[
            BmpModifiedOccurrence(
                booking_id="edited",
                original_start=original_start,
                room_id=str(actual.room_id),
                start=original_start,
                end=original_start + dtm.timedelta(minutes=90),
                room_response="Accept",
                participant_emails=["replacement@example.test"],
            )
        ],
    )

    master, edited = auto_booking_dtos(saved)

    assert master.participant_emails == [TEACHER]
    assert edited.participant_emails == ["replacement@example.test"]
