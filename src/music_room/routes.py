"""Download public and personal Music Room calendars."""

from fastapi import APIRouter, HTTPException, Response
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute

from src.music_room.calendars import booking_calendar
from src.music_room.dependencies import S2S, BookingRepoDep, PublicOrS2SDep, UserOrS2SDep, UserRepoDep, resolve_actor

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
async def get_music_room_ics(booking_repo: BookingRepoDep, _: PublicOrS2SDep) -> Response:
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
async def get_user_ics(
    booking_repo: BookingRepoDep, user_id: int, auth: UserOrS2SDep, user_repo: UserRepoDep
) -> Response:
    if not S2S.matches(auth.claims):
        actor = await resolve_actor(auth, user_repo)
        if user_id != actor.id:
            raise HTTPException(403, "Not enough permissions")
    return await booking_calendar(booking_repo, user_id)
