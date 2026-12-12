"""Music Room calendars, lookup by email and user export."""

from typing import Annotated, Any

from fastapi import APIRouter, Query, Response
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from pydantic import EmailStr

from src.music_room.calendars import booking_calendar
from src.music_room.dependencies import BookingRepoDep, MusicS2SDep, UserRepoDep
from src.music_room.modules.users.service import DOCX_MEDIA_TYPE, export_users

router = APIRouter(prefix="/s2s", tags=["S2S"], route_class=AutoDeriveResponsesAPIRoute)
ICS_RESPONSE: dict[int | str, dict[str, Any]] = {
    200: {"content": {"text/calendar": {"schema": {"type": "string", "format": "binary"}}}}
}


@router.get("/music-room.ics", responses=ICS_RESPONSE, response_class=Response)
async def get_music_room_ics(bookings: BookingRepoDep, _: MusicS2SDep) -> Response:
    return await booking_calendar(bookings)


@router.get("/users/user_id")
async def get_user_id(users: UserRepoDep, auth: MusicS2SDep, email: Annotated[EmailStr, Query()]) -> int | None:
    auth.audit_target("music-room.lookup", {"email": str(email)})
    return await users.get_user_id(email=str(email))


@router.get("/users/{local_user_id}/bookings.ics", responses=ICS_RESPONSE, response_class=Response)
async def get_user_ics(bookings: BookingRepoDep, auth: MusicS2SDep, local_user_id: int) -> Response:
    auth.audit_target("music-room.user-calendar", {"local_user_id": local_user_id})
    return await booking_calendar(bookings, local_user_id)


@router.get(
    "/users/export",
    responses={200: {"content": {DOCX_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}}}},
    response_class=Response,
)
async def get_list_of_all_users(users: UserRepoDep, auth: MusicS2SDep) -> Response:
    auth.audit_target("music-room.export-users", {"all_users": 1})
    return await export_users(users)
