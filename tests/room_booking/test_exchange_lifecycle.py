"""Exchange boundary contracts. All EWS reads/writes are local fakes."""

import asyncio
import datetime as dtm
from types import SimpleNamespace
from unittest.mock import MagicMock

import exchangelib
import exchangelib.errors
import pytest
from exchangelib.items.calendar_item import MeetingResponse
from exchangelib.properties import AssociatedCalendarItemId, ConversationId
from fastapi import HTTPException

from src.room_booking.modules.bookings import exchange_repository as exchange_module
from src.room_booking.modules.rooms.repository import room_repository
from tests.room_booking.datetime_helpers import msk


class FakeQuery:
    def __init__(self, items=(), error=None):
        self.items = list(items)
        self.error = error
        self.page_size = None
        self.chunk_size = None

    def __iter__(self):
        if self.error is not None:
            raise self.error
        return iter(self.items)


@pytest.fixture
def exchange_boundary(monkeypatch):
    repo = exchange_module.ExchangeBookingRepository(
        "https://ews.invalid/EWS/Exchange.asmx", "bmp-test@innopolis.ru", "test-only"
    )
    calendar = MagicMock(spec=exchangelib.folders.Calendar)
    calendar.id = "calendar-id"
    calendar.account = repo.account
    repo.account.__dict__["root"] = MagicMock()
    repo.account.__dict__["calendar"] = calendar
    inbox = MagicMock()
    inbox.filter.return_value.order_by.return_value = []
    repo.account.__dict__["inbox"] = inbox
    room_calendar = MagicMock()
    room_calendar.all.return_value.only.return_value = []
    room_calendar.view.return_value.only.return_value = FakeQuery()
    # Keep real Account/Calendar construction; fake only the external folder lookup.
    monkeypatch.setattr(
        exchangelib.Account,
        "calendar",
        property(lambda account: calendar if account is repo.account else room_calendar),
    )
    room = room_repository.get_by_id("3.1")
    assert room is not None
    item = exchangelib.CalendarItem(
        account=repo.account,
        folder=calendar,
        id="item-1",
        changekey="change-1",
        uid="uid-1",
        subject="Auto: Algebra",
        start=msk(2026, 9, 11, 10),
        end=msk(2026, 9, 11, 11),
        organizer=exchangelib.Mailbox(email_address=repo.account_email),
        resources=[
            exchangelib.Attendee(
                mailbox=exchangelib.Mailbox(email_address=room.resource_email), response_type="NoResponseReceived"
            )
        ],
        categories=["Auto", "InnoHassleOperation:operation-1"],
        conversation_id=ConversationId(id="conversation-1"),
        datetime_created=msk(2026, 9, 8, 10),
    )
    calendar.get.return_value = item
    calendar.filter.return_value = [item]
    calendar.all.return_value = [item]
    writes = []
    monkeypatch.setattr(exchangelib.CalendarItem, "cancel", lambda self, **kwargs: writes.append((self.id, kwargs)))
    return SimpleNamespace(
        repo=repo, calendar=calendar, inbox=inbox, room_calendar=room_calendar, room=room, item=item, writes=writes
    )


@pytest.mark.parametrize(
    ("end", "response_type", "should_cancel"),
    [
        (exchangelib.EWSDateTime(2026, 9, 11, 8, 59, tzinfo=exchangelib.UTC), "Decline", False),
        (exchangelib.EWSDateTime(2026, 9, 11, 9, tzinfo=exchangelib.UTC), "Decline", False),
        (exchangelib.EWSDateTime(2026, 9, 11, 9, 1, tzinfo=exchangelib.UTC), "Decline", True),
        (exchangelib.EWSDateTime(2026, 9, 12, 9, tzinfo=exchangelib.UTC), "Decline", True),
        (exchangelib.EWSDateTime(2026, 9, 12, 9, tzinfo=exchangelib.UTC), "Accept", False),
        (exchangelib.EWSDate(2026, 9, 10), "Decline", False),
        (exchangelib.EWSDate(2026, 9, 11), "Decline", True),
    ],
    ids=["past", "at-end", "ongoing", "future", "accepted", "all-day-yesterday", "all-day-today"],
)
def test_outlook_decline_cancels_only_unfinished_bookings(
    room_booking_client, exchange_boundary, monkeypatch, end, response_type, should_cancel
):
    from src.room_booking import app

    repo, item = exchange_boundary.repo, exchange_boundary.item
    repo.subscription_id = "test-subscription"
    item.is_all_day = not isinstance(end, dtm.datetime)
    item.start = end if item.is_all_day else end - dtm.timedelta(hours=1)
    item.end = end
    item.required_attendees = [
        exchangelib.Attendee(
            mailbox=exchangelib.Mailbox(email_address="guest@example.org"), response_type=response_type
        )
    ]
    repo.account.root.get.return_value = item
    monkeypatch.setattr(exchange_module, "exchange_booking_repository", repo)
    clock = MagicMock(wraps=dtm)
    clock.datetime.now.return_value = dtm.datetime(2026, 9, 11, 9, tzinfo=dtm.UTC).astimezone(app.msk_timezone)
    monkeypatch.setattr(app, "dtm", clock)

    notification = b"""<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"
        xmlns:m="http://schemas.microsoft.com/exchange/services/2006/messages"
        xmlns:t="http://schemas.microsoft.com/exchange/services/2006/types">
      <s:Body><m:SendNotification><m:ResponseMessages>
        <m:SendNotificationResponseMessage ResponseClass="Success">
          <m:ResponseCode>NoError</m:ResponseCode>
          <m:Notification>
            <t:SubscriptionId>test-subscription</t:SubscriptionId>
            <t:ModifiedEvent><t:ItemId Id="item-1"/></t:ModifiedEvent>
          </m:Notification>
        </m:SendNotificationResponseMessage>
      </m:ResponseMessages></m:SendNotification></s:Body>
    </s:Envelope>"""
    result = room_booking_client.post("/ews-callback", content=notification)

    assert result.status_code == 201
    assert [item_id for item_id, _ in exchange_boundary.writes] == ([item.id] if should_cancel else [])


def response(boundary, status, *, associated=True, sender=None, minute=0):
    classes = {"Accept": "Pos", "Tentative": "Tent", "Decline": "Neg"}
    return MeetingResponse(
        id=f"message-{status}",
        item_class=f"IPM.Schedule.Meeting.Resp.{classes[status]}",
        sender=exchangelib.Mailbox(email_address=sender or boundary.room.resource_email),
        associated_calendar_item_id=AssociatedCalendarItemId(id=boundary.item.id) if associated else None,
        conversation_id=ConversationId(id="conversation-1"),
        text_body=f"Room says {status}",
        datetime_received=msk(2026, 9, 8, 11, minute),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["Accept", "Tentative", "Decline"])
async def test_early_response_recovered_without_notification(exchange_boundary, status):
    b = exchange_boundary
    b.inbox.filter.return_value.order_by.return_value = [response(b, status, associated=False)]
    booking, body = await b.repo._confirm_booking(room=b.room, item_id=b.item.id, wait_before_poll=False, timeout_s=0)
    assert booking.room_response == status
    assert booking.room_presence == "unknown"
    assert booking.uid == "uid-1"
    assert body == f"Room says {status}"
    assert b.writes == []


@pytest.mark.asyncio
async def test_confirmation_timeout_retains_request(exchange_boundary):
    b = exchange_boundary
    booking, _ = await b.repo._confirm_booking(room=b.room, item_id=b.item.id, wait_before_poll=False, timeout_s=0)
    assert booking.outlook_booking_id == "item-1"
    assert booking.room_response == "NoResponseReceived"
    assert booking.room_presence == "unknown"
    assert b.writes == []


@pytest.mark.asyncio
async def test_unrelated_sender_and_conversation_not_correlated(exchange_boundary):
    b = exchange_boundary
    wrong_sender = response(b, "Decline", sender="someone@innopolis.ru")
    wrong_identity = response(b, "Decline", associated=False)
    wrong_identity.conversation_id = ConversationId(id="other-conversation")
    b.inbox.filter.return_value.order_by.return_value = [wrong_sender, wrong_identity]
    booking, _ = await b.repo._confirm_booking(room=b.room, item_id=b.item.id, wait_before_poll=False, timeout_s=0)
    assert booking.room_response == "NoResponseReceived"
    assert b.writes == []


@pytest.mark.asyncio
async def test_poller_delivers_on_owning_loop(exchange_boundary):
    b = exchange_boundary
    message = response(b, "Accept")
    b.repo._inbox_pull_subscription_id = "subscription"
    b.repo._inbox_pull_watermark = "watermark"
    b.inbox.get_events.return_value = [
        SimpleNamespace(
            events=[SimpleNamespace(item_id=SimpleNamespace(id=message.id, changekey="m-change"), watermark="next")],
            more_events=False,
        )
    ]
    b.inbox.get.return_value = message
    wait = exchange_module._RoomWait(
        room_email=b.room.resource_email, calendar_item=b.item, loop=asyncio.get_running_loop()
    )
    b.repo._room_waits[b.item.id] = wait
    await asyncio.to_thread(b.repo._inbox_poll_step)
    await asyncio.wait_for(wait.event.wait(), 1)
    assert wait.result is not None
    assert wait.result[0] == "Accept"


@pytest.mark.asyncio
async def test_same_slot_distinct_organizer_meetings_survive_merge(exchange_boundary):
    b = exchange_boundary
    start, end = b.item.start, b.item.end
    first = b.repo.booking_from_calendar_item(b.item, room_id=b.room.id)
    second = first.model_copy(update={"outlook_booking_id": "item-2", "uid": "uid-2"})
    busy = first.model_copy(
        update={
            "source": "free_busy",
            "uid": None,
            "outlook_booking_id": None,
            "outlook_entry_id": "room-entry",
            "busy_type": "Tentative",
        }
    )
    await b.repo._cache_from_account_calendar.update_cache(b.room.id, [first, second], start, end)
    await b.repo._cache_from_busy_info.update_cache(b.room.id, [busy], start, end)
    bookings = await b.repo.get_bookings_for_room(b.room.id, start, end)
    assert len(bookings) == 2
    assert {booking.outlook_booking_id for booking in bookings} == {"item-1", "item-2"}
    assert len({booking.id for booking in bookings}) == 2


@pytest.mark.parametrize("busy_end_hour", [11, 12])
def test_bookings_list_matches_free_busy_by_room_and_window(
    exchange_boundary, room_booking_client, api_key_headers, monkeypatch, busy_end_hour
):
    from src.room_booking.modules.bookings import routes

    b = exchange_boundary
    monkeypatch.setattr(routes, "exchange_booking_repository", b.repo)
    b.calendar.view.return_value.only.return_value = FakeQuery([b.item])
    protocol = MagicMock()
    protocol.get_free_busy_info.return_value = [
        SimpleNamespace(
            view_type="Detailed",
            calendar_events=[
                SimpleNamespace(
                    start=b.item.start,
                    end=msk(2026, 9, 11, busy_end_hour),
                    details=SimpleNamespace(
                        subject="Algebra from room calendar", location=None, id="room-mailbox-entry"
                    ),
                    busy_type="Busy",
                )
            ],
        )
    ]
    b.repo.account.protocol = protocol

    response = room_booking_client.get(
        "/bookings/",
        headers=api_key_headers,
        params={"room_id": b.room.id, "start": b.item.start.isoformat(), "end": msk(2026, 9, 11, 13).isoformat()},
    )

    assert response.status_code == 200
    bookings = response.json()
    assert len(bookings) == (1 if busy_end_hour == 11 else 2)
    organizer_booking = next(booking for booking in bookings if booking["outlook_booking_id"] == b.item.id)
    assert organizer_booking["title"] == b.item.subject
    assert organizer_booking["uid"] == b.item.uid
    assert organizer_booking["attendees"][0]["assosiated_room_id"] == b.room.id
    if busy_end_hour != 11:
        assert any(booking["outlook_entry_id"] == "room-mailbox-entry" for booking in bookings)


@pytest.mark.asyncio
async def test_recent_cancellation_does_not_hide_fetched_conflict(exchange_boundary):
    b = exchange_boundary
    booking = b.repo.booking_from_calendar_item(b.item, room_id=b.room.id)
    await b.repo._cache_from_account_calendar.update_cache(b.room.id, [booking], b.item.start, b.item.end)
    await b.repo._cache_from_busy_info.update_cache(b.room.id, [], b.item.start, b.item.end)
    await b.repo._recently.mark_canceled(b.item.id)
    result = await b.repo.get_bookings_for_room(b.room.id, b.item.start, b.item.end)
    assert len(result) == 1
    assert result[0].outlook_booking_id == b.item.id


@pytest.mark.asyncio
async def test_saved_request_with_response_read_failure_keeps_identity(exchange_boundary, monkeypatch):
    b = exchange_boundary

    def save(item, **kwargs):
        item.id = "saved-id"
        item.changekey = "saved-change"

    monkeypatch.setattr(exchangelib.CalendarItem, "save", save)
    b.calendar.get.side_effect = exchangelib.errors.ErrorAccessDenied("unavailable")
    booking = await exchange_module.ExchangeBookingRepository.create_booking(
        b.repo,
        room=b.room,
        start=b.item.start,
        end=b.item.end,
        title="Meeting",
        participant_emails=[],
    )
    assert booking.outlook_booking_id == "saved-id"
    assert booking.room_response == "Unknown"
    assert b.writes == []


@pytest.mark.asyncio
async def test_unavailable_free_busy_never_means_free(exchange_boundary):
    b = exchange_boundary
    protocol = MagicMock()
    protocol.get_free_busy_info.return_value = [SimpleNamespace(view_type="None", calendar_events=None)]
    b.repo.account.protocol = protocol
    with pytest.raises(HTTPException, match="availability unavailable"):
        await b.repo._fetch_bookings_from_busy_info([b.room], b.item.start, b.item.end, use_cache=False)


@pytest.mark.asyncio
async def test_free_busy_retains_tentative_and_anonymous_distinct_entries(exchange_boundary):
    b = exchange_boundary
    protocol = MagicMock()
    protocol.get_free_busy_info.return_value = [
        SimpleNamespace(
            view_type="Detailed",
            calendar_events=[
                SimpleNamespace(start=b.item.start, end=b.item.end, details=None, busy_type="Tentative"),
                SimpleNamespace(start=b.item.start, end=b.item.end, details=None, busy_type="Busy"),
            ],
        )
    ]
    b.repo.account.protocol = protocol
    result = await b.repo._fetch_bookings_from_busy_info([b.room], b.item.start, b.item.end, use_cache=False)
    bookings = result[b.room.id]
    assert len(bookings) == 2
    assert bookings[0].busy_type == "Tentative"
    assert bookings[0].id != bookings[1].id


@pytest.mark.asyncio
async def test_calendar_view_splits_on_find_count_limit_and_deduplicates(exchange_boundary):
    b = exchange_boundary
    start = msk(2026, 12, 6, 0)
    end = msk(2026, 12, 8, 0)
    shared = SimpleNamespace(id="shared")
    calls = []

    def view(view_start, view_end):
        calls.append((view_start, view_end))
        result = MagicMock()
        if view_end - view_start > dtm.timedelta(days=1):
            result.only.return_value = FakeQuery(error=exchangelib.errors.ErrorExceededFindCountLimit("too many items"))
        else:
            own = SimpleNamespace(id=f"{view_start.isoformat()}-{view_end.isoformat()}")
            result.only.return_value = FakeQuery([own, shared])
        return result

    b.calendar.view.side_effect = view
    items = await b.repo._fetch_calendar_view(start, end)

    assert len(calls) == 3
    assert [item.id for item in items if item.id == "shared"] == ["shared"]
    assert len({item.id for item in items}) == 3
