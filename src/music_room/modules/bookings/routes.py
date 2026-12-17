"""Book the Music Room, cancel bookings, and view its daily or weekly schedule.

Booking allowances depend on the user status and apply per day and calendar week (Monday through Sunday).
"""

__all__ = ["router"]

import datetime as dtm
from typing import Annotated

from fastapi import APIRouter, Query, Response
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute

from src.common_datetime import moscow_today
from src.music_room.dependencies import BookingRepoDep, UserRepoDep, VerifiedUserDep
from src.music_room.exceptions import (
    CollisionInBookings,
    ForbiddenException,
    IncorrectOffset,
    NoSuchBooking,
    NotEnoughDailyHoursToBook,
    NotEnoughWeeklyHoursToBook,
    NotWorkingHours,
)
from src.music_room.modules.bookings.schemas import CreateBooking, ViewBooking
from src.music_room.modules.users.schemas import UserStatus
from src.music_room.tools import count_duration, is_offset_correct, is_sc_working

router = APIRouter(tags=["Bookings"], route_class=AutoDeriveResponsesAPIRoute)


def _get_start_of_week() -> dtm.date:
    current_date = moscow_today()
    return current_date - dtm.timedelta(days=current_date.weekday())


@router.post("/bookings/")
async def create_booking(
    user_repo: UserRepoDep, booking_repo: BookingRepoDep, booking: CreateBooking, verified: VerifiedUserDep
) -> ViewBooking | str:
    user_id = verified.user_id
    if not is_sc_working(booking.time_start, booking.time_end):
        raise NotWorkingHours()

    collision = await booking_repo.check_collision(booking.time_start, booking.time_end)
    if collision is not None:
        raise CollisionInBookings()

    booking_duration = count_duration(booking.time_start, booking.time_end)

    if await user_repo.remaining_daily_hours(user_id, booking.time_start.date()) - booking_duration < 0:
        raise NotEnoughDailyHoursToBook()

    if await user_repo.remaining_weekly_hours(user_id, booking.time_start.date()) - booking_duration < 0:
        raise NotEnoughWeeklyHoursToBook()

    if not is_offset_correct(booking.time_start):
        raise IncorrectOffset()

    return await booking_repo.create(user_id, booking)


@router.delete("/bookings/{booking_id}")
async def delete_booking(
    user_repo: UserRepoDep, booking_repo: BookingRepoDep, booking_id: int, verified: VerifiedUserDep
) -> bool:
    booking = await booking_repo.get_booking(booking_id)

    if booking is None:
        raise NoSuchBooking()

    status = await user_repo.get_status(verified.user_id)

    if status != UserStatus.LORD and booking.user_id != verified.user_id:
        raise ForbiddenException()

    return await booking_repo.delete_booking(booking_id)


@router.get("/bookings/my_bookings")
async def get_my_bookings(booking_repo: BookingRepoDep, verified: VerifiedUserDep) -> list[ViewBooking]:
    return await booking_repo.get_user_bookings(verified.user_id)


@router.get(
    "/bookings/form_schedule",
    responses={200: {"content": {"image/png": {"schema": {"type": "string", "format": "binary"}}}}},
    response_class=Response,
)
async def form_schedule(
    booking_repo: BookingRepoDep,
    start_of_week: Annotated[dtm.date | None, Query(default_factory=_get_start_of_week)],
    from_user_id: int | None = None,
) -> Response:
    if start_of_week is None:
        start_of_week = _get_start_of_week()
    image_bytes = await booking_repo.form_schedule(start_of_week, from_user_id)
    return Response(content=image_bytes, media_type="image/png")


@router.get("/bookings/daily_bookings")
async def daily_bookings(booking_repo: BookingRepoDep, date: dtm.date) -> list[ViewBooking]:
    return await booking_repo.get_daily_bookings(date)
