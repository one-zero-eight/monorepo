"""
Routes for the rooms information.
"""

__all__ = ["router"]

import datetime as dtm

from fastapi import APIRouter, HTTPException

from src.room_booking.config_schema import AccessToRoom, Room
from src.room_booking.dependencies import UserOrAiAuthDep, UserOrAiDep, VerifiedDep, VerifiedOrRoomTvDep
from src.room_booking.modules.bookings.exchange_repository import Booking, exchange_booking_repository
from src.room_booking.modules.bookings.operations import can_book_room
from src.room_booking.modules.bookings.service import apply_related_to_me
from src.room_booking.modules.rooms.repository import room_repository
from src.room_booking.modules.rooms.schemas import CanBookResponse

router = APIRouter(tags=["Rooms"])


@router.get("/rooms/")
async def rooms(_: UserOrAiAuthDep, include_red: bool = False) -> list[Room]:
    return room_repository.get_all(include_red)


@router.get(
    "/rooms/my-access-list",
    responses={
        200: {"description": "Rooms with special access"},
    },
)
async def my_access_list(user: UserOrAiDep) -> list[Room]:
    """
    Get rooms that the user has special access to (f.e. 309A or 108 lecture room).
    """
    room_ids = list(room_repository.get_access_list_for_user(user.email).keys())
    rooms = room_repository.get_by_ids(room_ids)
    rooms = list(filter(None, rooms))
    return rooms


@router.get("/rooms/all-access-lists", responses={200: {"description": "All access lists"}})
async def all_access_lists(user: VerifiedDep) -> dict[str, list[AccessToRoom]]:
    if "innohassle_admin" not in user.roles:
        raise HTTPException(403, "User is not an admin")
    return room_repository.access_lists


@router.get(
    "/room/{id}",
    responses={
        200: {"description": "Room info"},
        404: {"description": "Room not found"},
    },
)
async def room_route(id: str, _: VerifiedDep) -> Room:
    room = room_repository.get_by_id(id)
    if room is None:
        raise HTTPException(404, "Room not found")
    return room


@router.get(
    "/room/{id}/can-book",
    responses={
        200: {"description": "Can book"},
        400: {"description": "Start must be before end"},
        403: {"description": "Invalid user"},
        404: {"description": "Room not found"},
    },
)
async def room_can_book_route(
    id: str, user: UserOrAiDep, start: dtm.datetime, end: dtm.datetime, is_update: bool = False
) -> CanBookResponse:
    """Check normal room access/time rules for the current Accounts actor."""
    return await can_book_room(id, user, start, end, is_update)


@router.get(
    "/room/{id}/bookings",
    responses={
        200: {"description": "Room bookings"},
        400: {"description": "Start must be before end"},
        404: {"description": "Room not found"},
    },
)
async def room_bookings_route(
    id: str, auth: VerifiedOrRoomTvDep, start: dtm.datetime, end: dtm.datetime
) -> list[Booking]:
    if start >= end:
        raise HTTPException(400, "Start must be before end")
    obj = room_repository.get_by_id(id)
    if obj is None:
        raise HTTPException(404, "Room not found")
    bookings = await exchange_booking_repository.get_bookings_for_room(room_id=id, from_dt=start, to_dt=end)
    return apply_related_to_me(bookings, auth)
