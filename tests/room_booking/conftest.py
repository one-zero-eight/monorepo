from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import exchangelib
import pytest
from exchangelib.properties import ConversationId
from fastapi.testclient import TestClient


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session")
def service_headers(make_service_token) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_service_token('room-booking/s2s')}"}


@pytest.fixture(scope="session")
def room_booking_client(request: pytest.FixtureRequest) -> Iterator[TestClient]:
    request.getfixturevalue("mock_inh_accounts_http")
    from src.room_booking import app as room_booking_app
    from src.room_booking.modules.bookings.exchange_repository import exchange_booking_repository

    with (
        patch.object(exchange_booking_repository, "start_inbox_poller"),
        patch.object(exchange_booking_repository, "stop_inbox_poller"),
        patch.object(exchange_booking_repository, "get_server_status", return_value=True),
        TestClient(room_booking_app.app, raise_server_exceptions=False) as client,
    ):
        yield client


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
    from src.room_booking.modules.bookings import exchange_repository as exchange_module
    from src.room_booking.modules.rooms.repository import room_repository
    from tests.room_booking.datetime_helpers import msk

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
