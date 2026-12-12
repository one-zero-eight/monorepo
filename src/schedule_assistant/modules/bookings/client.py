import datetime as dtm
from collections.abc import Callable
from typing import Any, Literal
from zoneinfo import ZoneInfo

import httpx
from pydantic import Field

from src.accounts_runtime import get_accounts
from src.auth.service_to_service import ServiceToServiceAuth
from src.clients.room_booking import (
    BmpBooking,
    BmpCreated,
    BmpCreateRequest,
    BmpDeleted,
    BmpDeleteRequest,
    BmpRoomRelease,
    BmpRoomWindow,
    BmpStatus,
    BmpUpdated,
    BmpUpdateRequest,
    RoomBookingClient,
)
from src.inh_accounts_sdk import InNoHassleAccounts
from src.schedule_assistant.config import settings
from src.schedule_assistant.schema_base import ScheduleAssistantSchema

MSK = ZoneInfo("Europe/Moscow")
HTTP_TIMEOUT_SECONDS = 120.0
"BMP requests take about a second; listing every Auto booking takes about ten"


class BookingDTO(ScheduleAssistantSchema):
    """A booking in Outlook: from a room's calendar, or an Auto booking organized by BMP."""

    event_id: str | None = None
    "ID of the event"
    title: str
    "Title of the booking"
    start_time: dtm.datetime = Field(validation_alias="start")
    "Start time of booking"
    end_time: dtm.datetime = Field(validation_alias="end")
    "End time of booking"
    room_id: str | None = None
    categories: list[str] | None = None
    "Outlook categories on the calendar item"
    recurrence: str | None = None
    "EWS recurrence XML for recurring masters"
    operation_id: str | None = None
    uid: str | None = None
    organizer_mailbox: str | None = None
    outlook_booking_id: str | None = None
    "BMP booking id; only set when we can manage the booking"
    outlook_entry_id: str | None = None
    "Hex Entry Id from Outlook free/busy. Set when we cannot manage the booking."
    room_response: Literal["Accept", "Tentative", "Decline", "Unknown", "NoResponseReceived", "Organizer"] | None = None
    busy_type: str | None = None
    source: Literal["organizer", "room", "free_busy"] = "organizer"
    source_item_id: str | None = None
    change_key: str | None = None
    attendees: list[dict[str, Any]] | None = None
    participant_emails: list[str] = Field(default_factory=list)
    can_cancel: bool = False
    series_booking_id: str | None = None
    occurrence_original_start: dtm.datetime | None = None
    recurrence_complete: bool = Field(default_factory=lambda data: not bool(data.get("recurrence")))
    deleted_occurrences: list[str] = Field(default_factory=list)
    modified_occurrences: list[dict[str, Any]] = Field(default_factory=list)


def booking_as_dict(booking: BookingDTO) -> dict[str, Any]:
    data = booking.model_dump(mode="json")
    data["start"] = data.pop("start_time")
    data["end"] = data.pop("end_time")
    return data


class RoomDTO(ScheduleAssistantSchema):
    """Room description."""

    id: str
    "Room slug"
    title: str | None = None
    "Room title"
    short_name: str | None = None
    "Shorter version of room title"
    my_uni_id: int | None = None
    "ID of room on My University portal"
    capacity: int | None = None
    "Room capacity, amount of people"
    access_level: Literal["yellow", "red", "special"] | None = None
    "Access level to the room. Yellow = for students. Red = for employees. Special = special rules apply."
    restrict_daytime: bool = False
    "Prohibit to book during working hours. True = this room is available only at night 19:00-8:00, or full day on weekends."


def _msk(value: dtm.datetime) -> str:
    return value.astimezone(MSK).isoformat()


def auto_booking_dtos(booking: BmpBooking) -> list[BookingDTO]:
    """Read an edited occurrence as a separate slot; it can have a different room than the series."""
    master = BookingDTO.model_validate(
        {
            "title": booking.title,
            "start": booking.start,
            "end": booking.end,
            "room_id": booking.room_id,
            "categories": booking.categories,
            "recurrence": booking.recurrence,
            "operation_id": booking.operation_id,
            "uid": booking.uid,
            "outlook_booking_id": booking.booking_id,
            "room_response": booking.room_response,
            "participant_emails": booking.participant_emails,
            # Cancelling a master also deletes its edited occurrences, which may be in other rooms.
            "can_cancel": not booking.modified_occurrences,
            # BMP reads the whole series, so its occurrences are known exactly.
            "recurrence_complete": True,
            "deleted_occurrences": [_msk(start) for start in booking.deleted_occurrences]
            + [_msk(item.original_start) for item in booking.modified_occurrences],
        }
    )
    return [
        master,
        *[
            master.model_copy(
                update={
                    "start_time": item.start,
                    "end_time": item.end,
                    "room_id": item.room_id,
                    "room_response": item.room_response,
                    "participant_emails": item.participant_emails,
                    "outlook_booking_id": item.booking_id,
                    "series_booking_id": booking.booking_id,
                    "occurrence_original_start": item.original_start,
                    "recurrence": None,
                    "deleted_occurrences": [],
                    "can_cancel": False,
                }
            )
            for item in booking.modified_occurrences
        ],
    ]


def schedule_assistant_accounts() -> InNoHassleAccounts:
    return get_accounts("schedule-assistant")


class BookingClient:
    def __init__(self, url: str, *, accounts: Callable[[], InNoHassleAccounts] = schedule_assistant_accounts) -> None:
        self.accounts = accounts
        self.url = url if url.endswith("/") else f"{url}/"
        self._http_client: httpx.AsyncClient | None = None
        self._api: RoomBookingClient | None = None

    @property
    def http_client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient()
        if self._http_client.auth is None:
            room_booking_settings = settings.room_booking.model_copy(update={"api_url": self.url})
            self._http_client.auth = ServiceToServiceAuth(
                self.accounts(), room_booking_settings, audience="room-booking"
            )
        return self._http_client

    def api(self) -> RoomBookingClient:
        if self._api is None:
            self._api = RoomBookingClient(self.http_client, self.url, timeout=HTTP_TIMEOUT_SECONDS)
        return self._api

    async def aclose(self) -> None:
        if self._http_client is not None:
            await self._http_client.aclose()
            self._http_client = None
            self._api = None

    async def get_all_bookings(
        self, start: dtm.datetime, end: dtm.datetime, *, room_ids: list[str] | None = None
    ) -> list[BookingDTO]:
        bookings = await self.api().room_booking_s2s_bookings(start=start, end=end, include_red=True, room_ids=room_ids)
        return [BookingDTO.model_validate(booking.model_dump(exclude_unset=True)) for booking in bookings]

    async def get_rooms(self) -> list[RoomDTO]:
        rooms = await self.api().room_booking_s2s_rooms(include_red=True)
        return [RoomDTO.model_validate(room.model_dump(exclude_unset=True)) for room in rooms]

    async def get_auto_bookings(self, start: dtm.datetime, end: dtm.datetime) -> list[BookingDTO]:
        bookings = await self.api().bmp_specialist_list_bookings(start, end)
        return [row for booking in bookings for row in auto_booking_dtos(booking)]

    async def create_bookings(self, requests: list[dict[str, Any]]) -> list[BmpCreated]:
        return await self.api().bmp_specialist_create_bookings([BmpCreateRequest.model_validate(r) for r in requests])

    async def booking_status(self, booking_ids: list[str]) -> list[BmpStatus]:
        return await self.api().bmp_specialist_booking_status(booking_ids)

    async def room_release(self, windows: list[BmpRoomWindow]) -> list[BmpRoomRelease]:
        return await self.api().bmp_specialist_room_release(windows)

    async def update_bookings(self, requests: list[BmpUpdateRequest]) -> list[BmpUpdated]:
        return await self.api().bmp_specialist_update_bookings(requests)

    async def delete_bookings(self, requests: list[BmpDeleteRequest]) -> list[BmpDeleted]:
        return await self.api().bmp_specialist_delete_bookings(requests)


booking_client: BookingClient = BookingClient(
    url=settings.room_booking.api_url,
)
