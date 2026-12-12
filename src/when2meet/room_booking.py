"""Find available rooms and manage bookings linked to meetings."""

import datetime as dtm
import json
from collections.abc import Awaitable, Callable

import httpx
from fastapi import HTTPException

from src.auth.scopes import ACCOUNTS_ID_HEADER
from src.clients.room_booking import (
    ApiError,
    CreateBookingRequest,
    PatchBookingRequest,
    RoomBookingClient,
)
from src.common_fastapi import require_integration
from src.when2meet.modules.events.schemas import (
    RoomBookingBooking,
    RoomBookingCanBook,
    RoomBookingCreatedBooking,
    RoomBookingRoom,
)


def _room_booking_error_detail(error: ApiError) -> object:
    try:
        data = json.loads(error.raw_body)
    except ValueError:
        return "Room Booking API returned an error"
    if isinstance(data, dict) and "detail" in data:
        return data["detail"]
    return data


async def _mutate[T](operation: Awaitable[T]) -> T:
    try:
        return await operation
    except ApiError as error:
        if error.status_code not in (400, 403, 404):
            raise
        raise HTTPException(error.status_code, _room_booking_error_detail(error)) from error


def room_booking_clients(http: httpx.AsyncClient, api_url: str) -> Callable[[str], RoomBookingClient]:
    def for_user(uid: str) -> RoomBookingClient:
        return RoomBookingClient(http, api_url, headers={ACCOUNTS_ID_HEADER: uid})

    return for_user


class RoomBookings:
    def __init__(self, for_user: Callable[[str], RoomBookingClient] | None, uid: str) -> None:
        self._client = for_user(uid) if for_user else None

    @property
    def api(self) -> RoomBookingClient:
        return require_integration(self._client, "Room Booking")

    async def create(self, body: CreateBookingRequest) -> RoomBookingCreatedBooking:
        booking = await _mutate(self.api.bookings_create_booking(body=body))
        return RoomBookingCreatedBooking.model_validate(booking.model_dump())

    async def update(self, outlook_booking_id: str, body: PatchBookingRequest) -> RoomBookingCreatedBooking:
        booking = await _mutate(self.api.bookings_update_booking(outlook_booking_id=outlook_booking_id, body=body))
        return RoomBookingCreatedBooking.model_validate(booking.model_dump())

    async def cancel(self, outlook_booking_id: str) -> None:
        await _mutate(self.api.bookings_delete_booking(outlook_booking_id=outlook_booking_id))

    async def list_rooms(self) -> list[RoomBookingRoom]:
        rooms = await self.api.rooms_rooms(include_red=True)
        return [RoomBookingRoom.model_validate(room.model_dump()) for room in rooms]

    async def list_bookings(
        self, room_ids: list[str], start: dtm.datetime, end: dtm.datetime
    ) -> list[RoomBookingBooking]:
        bookings = await self.api.bookings_bookings(room_ids=room_ids, start=start, end=end)
        return [RoomBookingBooking.model_validate(booking.model_dump()) for booking in bookings]

    async def can_book(self, room_id: str, start: dtm.datetime, end: dtm.datetime) -> RoomBookingCanBook:
        can_book = await self.api.rooms_room_can_book_route(id=room_id, start=start, end=end)
        return RoomBookingCanBook.model_validate(can_book.model_dump())
