"""Export Music Room calendars for Schedule."""

from typing import Any

from fastapi import APIRouter, Response
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute

from src.music_room.calendars import booking_calendar
from src.music_room.dependencies import BookingRepoDep, S2SDep

router = APIRouter(prefix="/s2s", tags=["S2S"], route_class=AutoDeriveResponsesAPIRoute)
ICS_RESPONSE: dict[int | str, dict[str, Any]] = {
    200: {"content": {"text/calendar": {"schema": {"type": "string", "format": "binary"}}}}
}


@router.get("/music-room.ics", responses=ICS_RESPONSE, response_class=Response)
async def get_music_room_ics(bookings: BookingRepoDep, _: S2SDep) -> Response:
    return await booking_calendar(bookings)


@router.get("/users/{local_user_id}/bookings.ics", responses=ICS_RESPONSE, response_class=Response)
async def get_user_ics(bookings: BookingRepoDep, _: S2SDep, local_user_id: int) -> Response:
    return await booking_calendar(bookings, local_user_id)
