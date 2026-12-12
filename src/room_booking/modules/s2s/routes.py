"""Room feeds and bookings. Changes on behalf of a user require actor_user_id and follow that user’s access rules."""

import datetime as dtm
from typing import Annotated

from fastapi import APIRouter, Path, Query

from src.accounts_runtime import AccountsDep
from src.auth.scopes import ACCOUNTS_ID_PATTERN
from src.room_booking.config_schema import Room
from src.room_booking.dependencies import S2SActorDep, S2SDep
from src.room_booking.modules.bookings import operations
from src.room_booking.modules.bookings.schemas import Booking, CreateBookingRequest, PatchBookingRequest
from src.room_booking.modules.rooms.repository import room_repository
from src.room_booking.modules.rooms.schemas import CanBookResponse

router = APIRouter(prefix="/s2s", tags=["Room Booking S2S"])


@router.get("/rooms/")
async def rooms(_: S2SDep, include_red: bool = False) -> list[Room]:
    return room_repository.get_all(include_red)


@router.get("/bookings/")
async def bookings(
    _: S2SDep,
    room_id: str | None = None,
    room_ids: Annotated[list[str] | None, Query()] = None,
    start: dtm.datetime | None = None,
    end: dtm.datetime | None = None,
    include_red: bool = False,
) -> list[Booking]:
    result = await operations.list_bookings(room_id, room_ids, start, end, include_red)
    return [booking.model_copy(deep=True, update={"related_to_me": None}) for booking in result]


@router.get("/user/{user_id}/bookings")
async def get_user_bookings(
    accounts: AccountsDep,
    auth: S2SDep,
    user_id: Annotated[str, Path(pattern=f"^{ACCOUNTS_ID_PATTERN}$")],
    start: dtm.datetime | None = None,
    end: dtm.datetime | None = None,
) -> list[Booking]:
    auth.audit_target("room-booking.user-feed", {"user_id": user_id})
    return await operations.get_user_bookings(accounts, user_id, start, end)


@router.get("/room/{id}/can-book")
async def can_book(
    id: str,
    actor: S2SActorDep,
    auth: S2SDep,
    start: dtm.datetime,
    end: dtm.datetime,
    is_update: bool = False,
) -> CanBookResponse:
    auth.audit_target("room-booking.can-book", {"room_id": id}, actor=actor)
    return await operations.can_book_room(id, actor, start, end, is_update)


@router.post("/bookings/")
async def create_booking(actor: S2SActorDep, auth: S2SDep, request: CreateBookingRequest) -> Booking:
    auth.audit_target("room-booking.create", {"room_id": request.room_id}, actor=actor)
    return await operations.create_booking(actor, request)


@router.patch("/bookings/{outlook_booking_id:path}")
async def update_booking(
    outlook_booking_id: str,
    actor: S2SActorDep,
    auth: S2SDep,
    request: PatchBookingRequest,
) -> Booking:
    auth.audit_target("room-booking.update", {"booking_id": outlook_booking_id}, actor=actor)
    return await operations.update_booking(outlook_booking_id, actor, request)


@router.delete("/bookings/{outlook_booking_id:path}")
async def delete_booking(outlook_booking_id: str, actor: S2SActorDep, auth: S2SDep) -> None:
    auth.audit_target("room-booking.cancel", {"booking_id": outlook_booking_id}, actor=actor)
    await operations.cancel_booking(actor, outlook_booking_id)
