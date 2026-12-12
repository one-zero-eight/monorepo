"""Find available rooms and manage bookings linked to meetings."""

import datetime as dtm
import json
from collections.abc import Awaitable

from fastapi import HTTPException

from src.clients.room_booking import (
    ApiError,
    CreateBookingRequest,
    PatchBookingRequest,
    ResponseValidationError,
    RoomBookingClient,
    TransportError,
)
from src.logging_ import logger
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


async def _room_booking_call[T](operation: Awaitable[T], *, forward_client_errors: bool = False) -> T:
    try:
        return await operation
    except ApiError as exc:
        if forward_client_errors and exc.status_code in {400, 403, 404}:
            raise HTTPException(
                status_code=exc.status_code,
                detail=_room_booking_error_detail(exc),
            ) from exc
        logger.warning("Room Booking API returned an error", exc_info=True)
        raise HTTPException(status_code=502, detail="Room Booking API returned an error") from exc
    except TransportError as exc:
        logger.warning("Failed to call Room Booking API", exc_info=True)
        raise HTTPException(status_code=502, detail="Failed to call Room Booking API") from exc
    except ResponseValidationError as exc:
        if not 200 <= exc.status_code < 300:
            logger.warning("Room Booking API returned an error", exc_info=True)
            raise HTTPException(status_code=502, detail="Room Booking API returned an error") from exc
        logger.warning("Room Booking API returned an invalid response", exc_info=True)
        raise HTTPException(status_code=502, detail="Room Booking API returned an invalid response") from exc


class RoomBookings:
    def __init__(self, client: RoomBookingClient, *, enabled: bool = True):
        self._client = client
        self.enabled = enabled

    @property
    def api(self) -> RoomBookingClient:
        if not self.enabled:
            raise HTTPException(503, "Room Booking integration is not configured")
        return self._client

    async def create(self, body: CreateBookingRequest, actor_user_id: str) -> RoomBookingCreatedBooking:
        booking = await _room_booking_call(
            self.api.room_booking_s2s_create_booking(body=body, actor_user_id=actor_user_id),
            forward_client_errors=True,
        )
        return RoomBookingCreatedBooking.model_validate(booking.model_dump())

    async def update(
        self, outlook_booking_id: str, body: PatchBookingRequest, actor_user_id: str
    ) -> RoomBookingCreatedBooking:
        booking = await _room_booking_call(
            self.api.room_booking_s2s_update_booking(
                outlook_booking_id=outlook_booking_id, body=body, actor_user_id=actor_user_id
            ),
            forward_client_errors=True,
        )
        return RoomBookingCreatedBooking.model_validate(booking.model_dump())

    async def cancel(self, outlook_booking_id: str, actor_user_id: str) -> None:
        await _room_booking_call(
            self.api.room_booking_s2s_delete_booking(
                outlook_booking_id=outlook_booking_id, actor_user_id=actor_user_id
            ),
            forward_client_errors=True,
        )

    async def list_rooms(self) -> list[RoomBookingRoom]:
        rooms = await _room_booking_call(self.api.room_booking_s2s_rooms(include_red=True))
        return [RoomBookingRoom.model_validate(room.model_dump()) for room in rooms]

    async def list_bookings(
        self, room_ids: list[str], start: dtm.datetime, end: dtm.datetime
    ) -> list[RoomBookingBooking]:
        bookings = await _room_booking_call(self.api.room_booking_s2s_bookings(room_ids=room_ids, start=start, end=end))
        return [RoomBookingBooking.model_validate(booking.model_dump()) for booking in bookings]

    async def can_book(
        self, room_id: str, start: dtm.datetime, end: dtm.datetime, actor_user_id: str
    ) -> RoomBookingCanBook:
        can_book = await _room_booking_call(
            self.api.room_booking_s2s_can_book(id=room_id, actor_user_id=actor_user_id, start=start, end=end)
        )
        return RoomBookingCanBook.model_validate(can_book.model_dump())
