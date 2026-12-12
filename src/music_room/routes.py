"""Public and own-user calendar views; machine calendars live only under /s2s/."""

from fastapi import APIRouter, Response
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute

from src.auth import PublicDep
from src.music_room.calendars import booking_calendar
from src.music_room.dependencies import BookingRepoDep, UserActorDep
from src.music_room.exceptions import ForbiddenException

router = APIRouter(tags=["Root"], route_class=AutoDeriveResponsesAPIRoute)


@router.get(
    "/music-room.ics",
    responses={
        200: {
            "description": "ICS file with schedule of the music room",
            "content": {"text/calendar": {"schema": {"type": "string", "format": "binary"}}},
        },
    },
    response_class=Response,
    tags=["ICS"],
)
async def get_music_room_ics(booking_repo: BookingRepoDep, _: PublicDep) -> Response:
    return await booking_calendar(booking_repo)


@router.get(
    "/users/{user_id}/bookings.ics",
    responses={
        200: {
            "description": "ICS file with schedule of the user",
            "content": {"text/calendar": {"schema": {"type": "string", "format": "binary"}}},
        },
    },
    response_class=Response,
    tags=["Users", "ICS"],
)
async def get_user_ics(booking_repo: BookingRepoDep, user_id: int, verification: UserActorDep) -> Response:
    if user_id != verification.user_id:
        raise ForbiddenException()
    return await booking_calendar(booking_repo, user_id)
