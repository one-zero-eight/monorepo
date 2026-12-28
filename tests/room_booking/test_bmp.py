"""BMP bookings against a fake Exchange: only the exchangelib account's EWS calls are replaced."""

import datetime as dtm
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import exchangelib
import exchangelib.errors
import pytest
from exchangelib.items import (
    MOVE_TO_DELETED_ITEMS,
    NEVER_OVERWRITE,
    SEND_TO_ALL_AND_SAVE_COPY,
    SEND_TO_CHANGED_AND_SAVE_COPY,
)
from exchangelib.recurrence import Recurrence
from fastapi.testclient import TestClient

from src.room_booking.modules.bmp.repository import BmpRepository
from src.room_booking.modules.bmp.schemas import (
    BmpCreated,
    BmpCreateRequest,
    BmpDeleteRequest,
    BmpExpectedPlacement,
    BmpRoomWindow,
    BmpUpdateRequest,
)
from src.room_booking.modules.bookings import patch_exchangelib  # noqa: F401
from src.room_booking.modules.bookings.recurrence import Weekday, WeeklyUntilPattern, recurrence_to_xml
from src.room_booking.modules.rooms.repository import room_repository

MSK = ZoneInfo("Europe/Moscow")
START = dtm.datetime(2026, 9, 11, 10, tzinfo=MSK)
END = START + dtm.timedelta(hours=1)
ROOM = room_repository.room_by_id["3.1"]


def attendee(email: str, response: str = "Tentative") -> exchangelib.Attendee:
    return exchangelib.Attendee(mailbox=exchangelib.Mailbox(email_address=email), response_type=response)


def meeting(item_id: str, **fields: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "id": item_id,
        "uid": f"uid-{item_id}",
        "subject": "Auto: Algebra",
        "start": START,
        "end": END,
        "categories": ["Auto"],
        "operation_id": None,
        "resources": [attendee(ROOM.resource_email)],
        "required_attendees": None,
        "optional_attendees": None,
        "recurrence": None,
        "deleted_occurrences": None,
        "modified_occurrences": None,
    }
    # `occurrence(index)` builds an OccurrenceItemId; the fake Exchange receives this tuple instead.
    return SimpleNamespace(occurrence=lambda index: ("occurrence", item_id, index), **(values | fields))


def weekly(weeks: int) -> WeeklyUntilPattern:
    return WeeklyUntilPattern(
        weekday=Weekday.friday, start_date=START.date(), until_date=START.date() + dtm.timedelta(weeks=weeks - 1)
    )


class Query:
    """What `calendar.filter(...)` / `calendar.view(...)` return: iterable, with `.only(...)`."""

    def __init__(self, items: list[Any] | None = None) -> None:
        self.items = items or []

    def __iter__(self) -> Any:
        return iter(self.items)

    def only(self, *fields: str) -> Query:
        return self


@pytest.fixture
def exchange(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    repository = BmpRepository("https://ews.invalid/EWS/Exchange.asmx", "bmp@innopolis.ru", "test-only")
    calendar = MagicMock(spec=exchangelib.folders.Calendar)
    calendar.account = repository.account
    calendar.filter.return_value = Query()
    calendar.view.return_value = Query()
    monkeypatch.setattr(exchangelib.Account, "calendar", property(lambda account: calendar))
    account = repository.account
    account.bulk_create = MagicMock(return_value=[])
    account.fetch = MagicMock(return_value=[])
    account.bulk_delete = MagicMock(return_value=[])
    account.bulk_update = MagicMock(return_value=[])
    return SimpleNamespace(repository=repository, account=account, calendar=calendar)


def request(operation_id: str, room_id: str = "3.1") -> BmpCreateRequest:
    return BmpCreateRequest(operation_id=operation_id, room_id=room_id, title="Algebra", start=START, end=END)


def test_normalized_calendar_fields_keep_bmp_operation_id(exchange: SimpleNamespace) -> None:
    calendar = exchangelib.folders.Calendar(root=exchangelib.folders.Root(account=exchange.account))
    fields = calendar.normalize_fields(fields=["operation_id", "start", "end"])

    assert {field.field.name for field in fields} == {"operation_id", "start", "end"}


def test_create_sends_new_operations_once_and_keeps_request_order(exchange: SimpleNamespace) -> None:
    exchange.calendar.filter.return_value = Query([meeting("old", operation_id="op-old")])
    exchange.account.bulk_create.return_value = [SimpleNamespace(id="new", changekey="ck")]
    exchange.account.fetch.return_value = [SimpleNamespace(id="new", uid="uid-new")]

    results = exchange.repository.create([request("op-new"), request("op-old"), request("op-room", room_id="nope")])

    assert results == [
        BmpCreated(operation_id="op-new", booking_id="new", uid="uid-new"),
        BmpCreated(operation_id="op-old", booking_id="old", uid="uid-old", existed=True),
        BmpCreated(operation_id="op-room", error="Unknown room"),
    ]
    [[_, [sent]], kwargs] = exchange.account.bulk_create.call_args
    assert kwargs["send_meeting_invitations"] == SEND_TO_ALL_AND_SAVE_COPY
    assert sent.subject == "Auto: Algebra"
    assert sent.operation_id == "op-new"
    assert sent.categories[0] == "Auto"
    assert [resource.mailbox.email_address for resource in sent.resources] == [ROOM.resource_email]


def test_create_invites_instructors_alongside_the_room_in_one_write(exchange: SimpleNamespace) -> None:
    booking = request("op-instructors")
    booking.participant_emails = ["teacher@example.test", "colleague@example.test"]
    exchange.account.bulk_create.return_value = [SimpleNamespace(id="new", changekey="ck")]
    exchange.account.fetch.return_value = [SimpleNamespace(id="new", uid="uid-new")]

    [result] = exchange.repository.create([booking])

    assert result.booking_id == "new"
    exchange.account.bulk_create.assert_called_once()
    [[_, [sent]], kwargs] = exchange.account.bulk_create.call_args
    assert kwargs["send_meeting_invitations"] == SEND_TO_ALL_AND_SAVE_COPY
    assert [attendee.mailbox.email_address for attendee in sent.required_attendees] == booking.participant_emails
    assert [resource.mailbox.email_address for resource in sent.resources] == [ROOM.resource_email]
    exchange.account.bulk_update.assert_not_called()


def participant_change(desired: list[str], expected: list[str], booking_id: str = "old") -> BmpUpdateRequest:
    return BmpUpdateRequest(
        booking_id=booking_id,
        room_id=ROOM.id,
        start=START,
        end=END,
        participant_emails=desired,
        expected=BmpExpectedPlacement(room_id=ROOM.id, start=START, end=END, participant_emails=expected),
    )


def test_adding_people_updates_the_existing_meeting_and_notifies_only_changed_guests(exchange: SimpleNamespace) -> None:
    old = meeting("old")
    exchange.account.fetch.return_value = [old]
    exchange.account.bulk_update.return_value = [("old", "fresh")]

    [result] = exchange.repository.update([participant_change(["teacher@example.test"], [])])

    assert result.updated and result.booking_id == "old"
    [(sent, fields)] = exchange.account.bulk_update.call_args.args[0]
    assert sent.uid == "uid-old" and (sent.start, sent.end) == (START, END)
    assert fields == ["required_attendees"]
    assert [person.mailbox.email_address for person in sent.required_attendees] == ["teacher@example.test"]
    assert sent.resources == [attendee(ROOM.resource_email)]
    assert (
        exchange.account.bulk_update.call_args.kwargs["send_meeting_invitations_or_cancellations"]
        == SEND_TO_CHANGED_AND_SAVE_COPY
    )
    exchange.account.bulk_create.assert_not_called()
    exchange.account.bulk_delete.assert_not_called()


@pytest.mark.parametrize("desired", [[], ["replacement@example.test"]])
def test_replacing_or_removing_people_preserves_resources(exchange: SimpleNamespace, desired: list[str]) -> None:
    old = meeting(
        "old",
        required_attendees=[attendee("teacher@example.test"), attendee(ROOM.resource_email)],
        optional_attendees=[attendee("optional@example.test")],
    )
    exchange.account.fetch.return_value = [old]
    exchange.account.bulk_update.return_value = [("old", "fresh")]

    [result] = exchange.repository.update(
        [participant_change(desired, ["teacher@example.test", "optional@example.test"])]
    )

    assert result.updated
    assert old.optional_attendees is None
    assert [person.mailbox.email_address for person in old.required_attendees] == [ROOM.resource_email, *desired]
    assert old.resources == [attendee(ROOM.resource_email)]
    assert set(exchange.account.bulk_update.call_args.args[0][0][1]) == {"required_attendees", "optional_attendees"}
    assert (
        exchange.account.bulk_update.call_args.kwargs["send_meeting_invitations_or_cancellations"]
        == SEND_TO_CHANGED_AND_SAVE_COPY
    )


def test_existing_attendee_answers_are_preserved_when_adding_another_person(exchange: SimpleNamespace) -> None:
    previous = attendee("previous@example.test", response="Accept")
    old = meeting("old", required_attendees=[previous])
    exchange.account.fetch.return_value = [old]
    exchange.account.bulk_update.return_value = [("old", "fresh")]

    [result] = exchange.repository.update(
        [participant_change(["previous@example.test", "new@example.test"], ["previous@example.test"])]
    )

    assert result.updated
    assert old.required_attendees[0] is previous and previous.response_type == "Accept"
    assert [person.mailbox.email_address for person in old.required_attendees] == [
        "previous@example.test",
        "new@example.test",
    ]


def test_room_mailboxes_cannot_be_added_as_invited_people(exchange: SimpleNamespace) -> None:
    exchange.account.fetch.return_value = [meeting("old")]

    [result] = exchange.repository.update([participant_change([ROOM.resource_email], [])])

    assert not result.updated and "resources" in str(result.error)
    exchange.account.bulk_update.assert_not_called()


def test_participant_snapshot_rejects_concurrent_changes(exchange: SimpleNamespace) -> None:
    exchange.account.fetch.return_value = [meeting("old", required_attendees=[attendee("someone@example.test")])]

    [result] = exchange.repository.update([participant_change(["teacher@example.test"], [])])

    assert not result.updated and "changed in Outlook" in str(result.error)
    exchange.account.bulk_update.assert_not_called()


def test_participant_retry_does_not_send_an_applied_invitation_again(exchange: SimpleNamespace) -> None:
    exchange.account.fetch.side_effect = [
        [meeting("old")],
        [meeting("old", required_attendees=[attendee("teacher@example.test")])],
    ]
    exchange.account.bulk_update.side_effect = exchangelib.errors.ErrorIrresolvableConflict("uncertain response")

    [result] = exchange.repository.update([participant_change(["teacher@example.test"], [])])

    assert result.updated
    exchange.account.bulk_update.assert_called_once()


def test_participant_order_case_and_duplicate_addresses_do_not_cause_resending(exchange: SimpleNamespace) -> None:
    exchange.account.fetch.return_value = [meeting("old", required_attendees=[attendee("Teacher@example.test")])]

    [result] = exchange.repository.update([participant_change(["teacher@EXAMPLE.test", "Teacher@example.test"], [])])

    assert result.updated
    exchange.account.bulk_update.assert_not_called()


def test_mixed_updates_use_separate_notification_modes_and_retry_only_the_failed_group(
    exchange: SimpleNamespace,
) -> None:
    exchange.account.fetch.side_effect = [[meeting("old"), meeting("move")], [meeting("move")]]
    exchange.account.bulk_update.side_effect = [
        [("old", "new")],
        exchangelib.errors.ErrorIrresolvableConflict("stale"),
        [("move", "fresh")],
    ]
    moving = BmpUpdateRequest(
        booking_id="move",
        room_id=ROOM.id,
        start=START + dtm.timedelta(hours=2),
        end=END + dtm.timedelta(hours=2),
        expected=BmpExpectedPlacement(room_id=ROOM.id, start=START, end=END),
    )

    results = exchange.repository.update([participant_change(["teacher@example.test"], []), moving])

    assert all(result.updated for result in results)
    assert [result.booking_id for result in results] == ["old", "move"]
    calls = exchange.account.bulk_update.call_args_list
    assert [call.kwargs["send_meeting_invitations_or_cancellations"] for call in calls] == [
        SEND_TO_CHANGED_AND_SAVE_COPY,
        SEND_TO_ALL_AND_SAVE_COPY,
        SEND_TO_ALL_AND_SAVE_COPY,
    ]
    assert [item.id for item, _ in calls[-1].args[0]] == ["move"]


def test_modified_occurrence_has_its_own_invitation_snapshot(exchange: SimpleNamespace) -> None:
    original = START + dtm.timedelta(weeks=1)
    master = meeting(
        "master",
        recurrence=weekly(3).to_exchangelib_recurrence(),
        modified_occurrences=[
            SimpleNamespace(id="edited", original_start=original, start=original, end=original + dtm.timedelta(hours=1))
        ],
    )
    edited = meeting(
        "edited",
        start=original,
        end=original + dtm.timedelta(hours=1),
        required_attendees=[attendee("previous@example.test")],
    )
    exchange.account.fetch.side_effect = [[master], [edited]]
    exchange.account.bulk_update.return_value = [("edited", "fresh")]
    change = participant_change(["replacement@example.test"], ["previous@example.test"], "master")
    change.occurrence_start = original
    change.start = change.expected.start = original
    change.end = change.expected.end = original + dtm.timedelta(hours=1)

    [result] = exchange.repository.update([change])

    assert result.updated and result.booking_id == "edited"
    [(sent, fields)] = exchange.account.bulk_update.call_args.args[0]
    assert sent.id == "edited" and fields == ["required_attendees"]
    assert [person.mailbox.email_address for person in sent.required_attendees] == ["replacement@example.test"]
    assert master.required_attendees is None


def test_listing_includes_people_but_not_rooms(exchange: SimpleNamespace) -> None:
    exchange.calendar.filter.return_value = Query(
        [
            meeting(
                "old",
                required_attendees=[attendee(ROOM.resource_email), attendee("teacher@example.test")],
                optional_attendees=[attendee("optional@example.test")],
            )
        ]
    )

    [booking] = exchange.repository.list_bookings(START, END)

    assert booking.participant_emails == ["teacher@example.test", "optional@example.test"]


def test_create_reports_a_rejected_item_without_hiding_the_others(exchange: SimpleNamespace) -> None:
    exchange.account.bulk_create.return_value = [
        exchangelib.errors.ErrorInvalidRecipients("bad recipient"),
        SimpleNamespace(id="second", changekey="ck"),
    ]
    exchange.account.fetch.return_value = [SimpleNamespace(id="second", uid="uid-second")]

    first, second = exchange.repository.create([request("op-1"), request("op-2")])

    assert first.booking_id is None
    assert "bad recipient" in str(first.error)
    assert second.booking_id == "second"


def test_create_keeps_booking_id_if_uid_lookup_fails(exchange: SimpleNamespace) -> None:
    exchange.account.bulk_create.return_value = [SimpleNamespace(id="sent", changekey="ck")]
    exchange.account.fetch.side_effect = exchangelib.errors.ErrorServerBusy("busy")

    [result] = exchange.repository.create([request("op")])

    assert result == BmpCreated(operation_id="op", booking_id="sent")


def test_status_reports_the_rooms_answer_and_missing_meetings(exchange: SimpleNamespace) -> None:
    exchange.account.fetch.return_value = [
        meeting("present", resources=[attendee(ROOM.resource_email, "Decline")]),
        exchangelib.errors.ErrorItemNotFound("gone"),
    ]

    present, gone = exchange.repository.status(["present", "gone"])

    assert (present.exists, present.room_id, present.room_response) == (True, "3.1", "Decline")
    assert (gone.exists, gone.room_response) == (False, None)


def test_delete_sends_cancellations_and_treats_missing_as_deleted(exchange: SimpleNamespace) -> None:
    exchange.account.bulk_delete.return_value = [
        True,
        exchangelib.errors.ErrorItemNotFound("gone"),
        exchangelib.errors.ErrorAccessDenied("no"),
    ]

    results = exchange.repository.delete([BmpDeleteRequest(booking_id=item) for item in ("a", "b", "c")])

    assert [(result.deleted, result.error) for result in results] == [(True, None), (True, None), (False, "no")]
    kwargs = exchange.account.bulk_delete.call_args.kwargs
    assert kwargs["delete_type"] == MOVE_TO_DELETED_ITEMS
    assert kwargs["send_meeting_cancellations"] == SEND_TO_ALL_AND_SAVE_COPY


def test_delete_occurrence_reads_it_by_position_and_deletes_only_it(exchange: SimpleNamespace) -> None:
    week = dtm.timedelta(weeks=1)
    series = meeting("series", recurrence=weekly(4).to_exchangelib_recurrence())
    exchange.account.fetch.side_effect = [[series], [meeting("occurrence-2", start=START + week, end=END + week)]]
    exchange.account.bulk_delete.return_value = [True]

    [found] = exchange.repository.delete([BmpDeleteRequest(booking_id="series", occurrence_start=START + week)])

    assert found.deleted
    assert exchange.account.fetch.call_args.kwargs["ids"] == [("occurrence", "series", 2)]
    assert exchange.account.bulk_delete.call_args.kwargs["ids"] == [("occurrence-2", None)]
    exchange.calendar.view.assert_not_called()


@pytest.mark.parametrize(
    ("start", "deleted"),
    [
        (START + dtm.timedelta(weeks=1, hours=1), []),
        (START + dtm.timedelta(weeks=1), [SimpleNamespace(start=START + dtm.timedelta(weeks=1))]),
        (START + dtm.timedelta(weeks=9), []),
    ],
    ids=["other time", "deleted", "after the series"],
)
def test_delete_occurrence_that_does_not_exist_sends_nothing(
    exchange: SimpleNamespace, start: dtm.datetime, deleted: list[SimpleNamespace]
) -> None:
    series = meeting("series", recurrence=weekly(4).to_exchangelib_recurrence(), deleted_occurrences=deleted)
    exchange.account.fetch.return_value = [series]

    [missing] = exchange.repository.delete([BmpDeleteRequest(booking_id="series", occurrence_start=start)])

    assert not missing.deleted
    assert missing.error == "No occurrence of this series starts at that time"
    assert exchange.account.fetch.call_count == 1
    exchange.account.bulk_delete.assert_not_called()


def test_released_reports_rooms_still_showing_the_exact_vacated_time(
    exchange: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    later = dtm.timedelta(hours=2)
    held = SimpleNamespace(start=START, end=END, busy_type="Tentative")
    free = SimpleNamespace(start=START + later, end=END + later, busy_type="Free")
    shifted = SimpleNamespace(start=START + later, end=END + later + later, busy_type="Busy")
    free_busy = MagicMock(
        return_value=[
            exchangelib.errors.ErrorMailRecipientNotFound("no such room"),
            SimpleNamespace(view_type="Detailed", calendar_events=[held, free, shifted]),
        ]
    )
    monkeypatch.setattr(exchange.account.protocol, "get_free_busy_info", free_busy)
    windows = [
        BmpRoomWindow(room_id="3.1", start=START, end=END),
        BmpRoomWindow(room_id="3.1", start=START + later, end=END + later),
        BmpRoomWindow(room_id="209", start=START, end=END),
        BmpRoomWindow(room_id="no-such-room", start=START, end=END),
    ]

    results = exchange.repository.released(windows)

    assert [result.released for result in results] == [False, True, None, None]
    assert results[3].error == "Unknown room"
    [[], kwargs] = free_busy.call_args
    # One request for all rooms of the window, sorted by room id.
    assert [account for account, _, _ in kwargs["accounts"]] == [
        room_repository.room_by_id["209"].resource_email,
        ROOM.resource_email,
    ]
    assert kwargs["requested_view"] == "Detailed"


def test_list_returns_room_meetings_overlapping_the_window(exchange: SimpleNamespace) -> None:
    exchange.calendar.filter.return_value = Query(
        [
            meeting("inside", operation_id="op-1"),
            meeting("later", start=START + dtm.timedelta(days=30), end=END + dtm.timedelta(days=30)),
            meeting("no-room", resources=[attendee("person@innopolis.ru")]),
        ]
    )

    bookings = exchange.repository.list_bookings(START - dtm.timedelta(days=1), START + dtm.timedelta(days=1))

    assert [(booking.booking_id, booking.operation_id, booking.room_id) for booking in bookings] == [
        ("inside", "op-1", "3.1")
    ]


def test_update_reuses_the_booking_and_sends_room_and_time_changes(exchange: SimpleNamespace) -> None:
    old = meeting("old", required_attendees=[attendee("attendee@example.test")])
    exchange.account.fetch.return_value = [old]
    exchange.account.bulk_update.return_value = [("old", "fresh")]
    target = room_repository.room_by_id["209"]
    change = BmpUpdateRequest(
        booking_id="old",
        expected=BmpExpectedPlacement(room_id=ROOM.id, start=START, end=END),
        room_id=target.id,
        start=START + dtm.timedelta(days=1, hours=1),
        end=END + dtm.timedelta(days=1, hours=1),
    )

    [result] = exchange.repository.update([change])

    assert result.updated and result.booking_id == "old"
    [(sent, fields)] = exchange.account.bulk_update.call_args.args[0]
    assert (sent.id, sent.start, sent.end) == ("old", change.start, change.end)
    assert set(fields) == {"start", "end", "resources", "location"}
    assert [resource.mailbox.email_address for resource in sent.resources] == [target.resource_email]
    assert sent.required_attendees == [attendee("attendee@example.test")]
    assert exchange.account.bulk_update.call_args.kwargs["conflict_resolution"] == NEVER_OVERWRITE
    assert (
        exchange.account.bulk_update.call_args.kwargs["send_meeting_invitations_or_cancellations"]
        == SEND_TO_ALL_AND_SAVE_COPY
    )
    exchange.account.bulk_create.assert_not_called()
    exchange.account.bulk_delete.assert_not_called()


def test_shorten_only_changes_recurrence_and_refreshes_changekey(exchange: SimpleNamespace) -> None:
    pattern = WeeklyUntilPattern(
        weekday=Weekday.friday, start_date=START.date(), until_date=START.date() + dtm.timedelta(weeks=4)
    )
    recurrence = pattern.to_exchangelib_recurrence()
    prior = meeting("series", recurrence=recurrence, changekey="before-reply")
    fresh = meeting("series", recurrence=pattern.to_exchangelib_recurrence(), changekey="after-reply")
    exchange.account.fetch.side_effect = [[prior], [fresh]]
    exchange.account.bulk_update.side_effect = [
        [exchangelib.errors.ErrorIrresolvableConflict("changed")],
        [("series", "done")],
    ]
    shortened = pattern.model_copy(update={"until_date": START.date() + dtm.timedelta(weeks=2)})
    request = BmpUpdateRequest(
        booking_id="series",
        room_id=ROOM.id,
        start=START,
        end=END,
        recurrence=shortened,
        expected=BmpExpectedPlacement(
            room_id=ROOM.id,
            start=START,
            end=END,
            recurrence=recurrence_to_xml(recurrence, version=exchange.account.version),
        ),
    )

    [result] = exchange.repository.update([request])

    assert result.updated
    assert exchange.account.fetch.call_count == 2
    [(item, fields)] = exchange.account.bulk_update.call_args.args[0]
    assert fields == ["recurrence"]
    assert item.changekey == "after-reply"
    assert item.recurrence.boundary.end == shortened.until_date


def test_raised_conflict_checks_partial_batch_success_before_retry(exchange: SimpleNamespace) -> None:
    later = dtm.timedelta(hours=1)
    expected = BmpExpectedPlacement(room_id=ROOM.id, start=START, end=END)
    requests = [
        BmpUpdateRequest(booking_id=item_id, room_id=ROOM.id, start=START + later, end=END + later, expected=expected)
        for item_id in ("saved", "stale")
    ]
    exchange.account.fetch.side_effect = [
        [meeting("saved"), meeting("stale")],
        [meeting("saved", start=START + later, end=END + later), meeting("stale")],
        [meeting("stale")],
    ]
    # The real UpdateItem parser raises from inside `list(...)`, discarding even successful results.
    conflict = exchangelib.errors.ErrorIrresolvableConflict("synthetic stale changekey")
    exchange.account.bulk_update.side_effect = [conflict, conflict]

    saved, stale = exchange.repository.update(requests)

    assert saved.updated and saved.booking_id == "saved"
    assert not stale.updated and stale.error is not None
    [(retry, fields)] = exchange.account.bulk_update.call_args.args[0]
    assert retry.id == "stale" and fields == ["start", "end"]
    assert exchange.account.bulk_update.call_count == 2
    assert exchange.account.fetch.call_count == 3


def test_update_rejects_stale_preview_and_replaying_a_success_sends_nothing(exchange: SimpleNamespace) -> None:
    expected = BmpExpectedPlacement(room_id=ROOM.id, start=START, end=END)
    later = dtm.timedelta(hours=3)
    request = BmpUpdateRequest(
        booking_id="old", expected=expected, room_id=ROOM.id, start=START + later, end=END + later
    )
    intermediate = dtm.timedelta(hours=1)
    exchange.account.fetch.side_effect = [
        [meeting("old", start=START + intermediate, end=END + intermediate)],
        [meeting("old", start=request.start, end=request.end)],
    ]
    [stale] = exchange.repository.update([request])
    [applied] = exchange.repository.update([request])
    assert not stale.updated and stale.error is not None and "refresh" in stale.error
    assert applied.updated and applied.booking_id == "old"
    exchange.account.bulk_update.assert_not_called()


def test_update_recognizes_applied_recurrence_read_back_from_outlook(exchange: SimpleNamespace) -> None:
    original = WeeklyUntilPattern(
        weekday=Weekday.friday, start_date=START.date(), until_date=START.date() + dtm.timedelta(weeks=4)
    )
    shortened = original.model_copy(update={"until_date": START.date() + dtm.timedelta(weeks=2)})
    version = exchange.account.version
    old_recurrence = original.to_exchangelib_recurrence()
    applied_xml = shortened.to_exchangelib_recurrence().to_xml(version=version)
    applied = Recurrence.from_xml(applied_xml, account=exchange.account)
    exchange.account.fetch.side_effect = [
        [meeting("series", recurrence=old_recurrence)],
        [meeting("series", recurrence=applied)],
    ]
    exchange.account.bulk_update.side_effect = exchangelib.errors.ErrorIrresolvableConflict("mixed batch response")
    request = BmpUpdateRequest(
        booking_id="series",
        room_id=ROOM.id,
        start=START,
        end=END,
        recurrence=shortened,
        expected=BmpExpectedPlacement(
            room_id=ROOM.id,
            start=START,
            end=END,
            recurrence=recurrence_to_xml(old_recurrence, version=version),
        ),
    )

    [result] = exchange.repository.update([request])

    assert result.updated and result.booking_id == "series"
    exchange.account.bulk_update.assert_called_once()


def test_shortening_a_series_with_exceptions_deletes_only_its_tail(exchange: SimpleNamespace) -> None:
    week = dtm.timedelta(weeks=1)
    later = dtm.timedelta(hours=2)
    recurrence = weekly(4).to_exchangelib_recurrence()
    moved = SimpleNamespace(
        id="moved-4", original_start=START + 3 * week, start=START + 3 * week + later, end=END + 3 * week + later
    )
    series = meeting(
        "series",
        recurrence=recurrence,
        deleted_occurrences=[SimpleNamespace(start=START + week)],
        modified_occurrences=[moved],
    )
    third = meeting("occurrence-3", start=START + 2 * week, end=END + 2 * week)
    exchange.account.fetch.side_effect = [[series], [third]]
    exchange.account.bulk_delete.return_value = [True, True]
    request = BmpUpdateRequest(
        booking_id="series",
        room_id=ROOM.id,
        start=START,
        end=END,
        recurrence=weekly(2),
        expected=BmpExpectedPlacement(
            room_id=ROOM.id,
            start=START,
            end=END,
            recurrence=recurrence_to_xml(recurrence, version=exchange.account.version),
        ),
    )

    [result] = exchange.repository.update([request])

    assert (result.updated, result.booking_id) == (True, "series")
    assert exchange.account.fetch.call_args.kwargs["ids"] == [("occurrence", "series", 3)]
    kwargs = exchange.account.bulk_delete.call_args.kwargs
    assert kwargs["ids"] == [third, ("moved-4", None)]
    assert kwargs["send_meeting_cancellations"] == SEND_TO_ALL_AND_SAVE_COPY
    exchange.account.bulk_update.assert_not_called()

    # A retry after the deletion finds nothing left to delete.
    gone = [SimpleNamespace(start=START + offset * week) for offset in (1, 2, 3)]
    exchange.account.fetch.side_effect = [[meeting("series", recurrence=recurrence, deleted_occurrences=gone)]]
    exchange.account.bulk_delete.reset_mock()
    [replayed] = exchange.repository.update([request])
    assert replayed.updated
    exchange.account.bulk_delete.assert_not_called()


def test_a_series_with_exceptions_is_not_moved(exchange: SimpleNamespace) -> None:
    recurrence = weekly(4).to_exchangelib_recurrence()
    exchange.account.fetch.return_value = [
        meeting("series", recurrence=recurrence, deleted_occurrences=[SimpleNamespace(start=START)])
    ]
    request = BmpUpdateRequest(
        booking_id="series",
        room_id="209",
        start=START,
        end=END,
        recurrence=weekly(2),
        expected=BmpExpectedPlacement(
            room_id=ROOM.id,
            start=START,
            end=END,
            recurrence=recurrence_to_xml(recurrence, version=exchange.account.version),
        ),
    )

    [result] = exchange.repository.update([request])

    assert not result.updated and result.error == "A series with exceptions can only be shortened, not moved"
    exchange.account.bulk_delete.assert_not_called()
    exchange.account.bulk_update.assert_not_called()


def test_update_moves_a_regular_occurrence_read_by_position(exchange: SimpleNamespace) -> None:
    week = dtm.timedelta(weeks=1)
    series = meeting("series", recurrence=weekly(3).to_exchangelib_recurrence())
    occurrence = meeting("occurrence-2", start=START + week, end=END + week)
    exchange.account.fetch.side_effect = [[series], [occurrence]]
    exchange.account.bulk_update.return_value = [("occurrence-2", "fresh")]
    change = BmpUpdateRequest(
        booking_id="series",
        occurrence_start=START + week,
        expected=BmpExpectedPlacement(room_id=ROOM.id, start=START + week, end=END + week),
        room_id="209",
        start=START + week,
        end=END + week,
    )

    [result] = exchange.repository.update([change])

    assert (result.updated, result.booking_id) == (True, "occurrence-2")
    assert exchange.account.fetch.call_args.kwargs["ids"] == [("occurrence", "series", 2)]
    [(sent, fields)] = exchange.account.bulk_update.call_args.args[0]
    assert sent is occurrence and set(fields) == {"resources", "location"}
    exchange.calendar.view.assert_not_called()


def test_edit_uses_an_occurrence_original_start_and_reports_its_new_room(exchange: SimpleNamespace) -> None:
    series = meeting(
        "series",
        recurrence=WeeklyUntilPattern(
            weekday=Weekday.friday,
            start_date=START.date(),
            until_date=START.date() + dtm.timedelta(weeks=3),
        ).to_exchangelib_recurrence(),
        modified_occurrences=[SimpleNamespace(id="child", original_start=START, start=START, end=END)],
    )
    child = meeting("child", start=START + dtm.timedelta(hours=2), end=END + dtm.timedelta(hours=2))
    change = BmpUpdateRequest(
        booking_id="series",
        occurrence_start=START,
        expected=BmpExpectedPlacement(room_id=ROOM.id, start=child.start, end=child.end),
        room_id="209",
        start=child.start,
        end=child.end,
    )
    exchange.account.fetch.side_effect = [[series], [child], [child]]
    exchange.account.bulk_update.return_value = [("child", "new")]
    [updated] = exchange.repository.update([change])
    assert updated.updated and updated.booking_id == "child"
    exchange.account.bulk_update.assert_called_once()
    exchange.account.bulk_create.assert_not_called()
    exchange.calendar.filter.return_value = Query([series])
    [listed] = exchange.repository.list_bookings(START - dtm.timedelta(days=1), END + dtm.timedelta(days=1))
    [modified] = listed.modified_occurrences
    assert (modified.original_start, modified.room_id, modified.booking_id) == (START, "209", "child")


def test_routes_require_the_service_grant(room_booking_client: TestClient) -> None:
    assert room_booking_client.post("/s2s/bmp/bookings/status", json=["a"]).status_code == 401


def test_create_route_rejects_reversed_times_and_duplicate_operations(
    room_booking_client: TestClient, service_headers: dict[str, str]
) -> None:
    base = {"room_id": "3.1", "title": "Algebra", "start": START.isoformat(), "end": END.isoformat()}

    reversed_times = room_booking_client.post(
        "/s2s/bmp/bookings",
        headers=service_headers,
        json=[{**base, "operation_id": "op-1", "start": END.isoformat(), "end": START.isoformat()}],
    )
    duplicates = room_booking_client.post(
        "/s2s/bmp/bookings", headers=service_headers, json=[{**base, "operation_id": "op-1"}] * 2
    )
    empty = room_booking_client.post("/s2s/bmp/bookings", headers=service_headers, json=[])

    assert reversed_times.status_code == 400
    assert duplicates.status_code == 400
    assert empty.status_code == 422


def test_invitation_updates_require_the_previous_participant_snapshot(
    room_booking_client: TestClient, service_headers: dict[str, str]
) -> None:
    change = participant_change(["teacher@example.test"], []).model_dump(mode="json")
    change["expected"].pop("participant_emails")

    response = room_booking_client.post("/s2s/bmp/bookings/update", headers=service_headers, json=[change])

    assert response.status_code == 400
    assert "Current participant_emails" in response.json()["detail"]


def test_throttled_exchange_answers_503_with_retry_after(
    room_booking_client: TestClient, service_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.room_booking.modules.bmp import routes

    def throttled(_requests: list[BmpDeleteRequest]) -> None:
        raise exchangelib.errors.ErrorServerBusy("busy", back_off=296.004)

    monkeypatch.setattr(routes.bmp_repository, "delete", throttled)

    response = room_booking_client.post("/s2s/bmp/bookings/delete", headers=service_headers, json=[{"booking_id": "a"}])

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "297"


def test_dropped_exchange_connection_answers_503_with_a_short_retry(
    room_booking_client: TestClient, service_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.room_booking.modules.bmp import routes

    def dropped(_ids: list[str]) -> None:
        raise exchangelib.errors.ErrorTimeoutExpired("Reraised from ConnectionError(Connection reset by peer)")

    monkeypatch.setattr(routes.bmp_repository, "status", dropped)

    response = room_booking_client.post("/s2s/bmp/bookings/status", headers=service_headers, json=["a"])

    assert response.status_code == 503
    assert response.headers["Retry-After"] == str(routes.TRANSIENT_RETRY_S)


def test_create_route_returns_repository_results(
    room_booking_client: TestClient, service_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.room_booking.modules.bmp import routes

    monkeypatch.setattr(
        routes.bmp_repository,
        "create",
        lambda requests: [BmpCreated(operation_id=r.operation_id, booking_id=f"id-{r.operation_id}") for r in requests],
    )

    response = room_booking_client.post(
        "/s2s/bmp/bookings",
        headers=service_headers,
        json=[
            {
                "operation_id": "op-1",
                "room_id": "3.1",
                "title": "Algebra",
                "start": START.isoformat(),
                "end": END.isoformat(),
            }
        ],
    )

    assert response.status_code == 200
    assert response.json()[0]["booking_id"] == "id-op-1"
