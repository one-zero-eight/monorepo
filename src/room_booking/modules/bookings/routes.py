"""Create, update and cancel room bookings."""

__all__ = ["router"]

import datetime as dtm
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, EmailStr

from src.accounts_runtime import AccountsDep
from src.auth import UserDep
from src.room_booking.dependencies import (
    S2S,
    BookingEditorDep,
    BookingReaderDep,
    BookingWriterDep,
    UserOrAiDep,
    UserOrTvDep,
    tv_room,
)
from src.room_booking.modules.bookings import operations
from src.room_booking.modules.bookings.exchange_repository import exchange_booking_repository
from src.room_booking.modules.bookings.schemas import (
    Booking,
    CreateBookingRequest,
    PatchBookingRequest,
)
from src.room_booking.modules.bookings.service import (
    calendar_item_to_booking,
    get_emails_to_attendees_index,
    set_related_to_me,
)
from src.room_booking.modules.rooms.repository import room_repository

router = APIRouter(
    tags=["Bookings"],
    responses={
        403: {"description": "Unauthorized"},
        429: {"description": "EWS error, probably Outlook is down"},
    },
)


@router.get(
    "/bookings/",
    responses={400: {"description": "Start must be before end"}, 404: {"description": "Room not found"}},
)
async def bookings(
    auth: BookingReaderDep,
    room_id: Annotated[str | None, Query(title="ID for getting single room bookings")] = None,
    room_ids: Annotated[list[str] | None, Query(title="IDs for multiple rooms bookings")] = None,
    start: Annotated[
        dtm.datetime | None, Query(description="Start date, if not provided, will be set to 7 days before current date")
    ] = None,
    end: Annotated[
        dtm.datetime | None, Query(description="End date, if not provided, will be set to 14 days after current date")
    ] = None,
    include_red: Annotated[bool, Query(description="Include red-access rooms bookings when getting all")] = False,
) -> list[Booking]:
    """
    Get bookings for all or for specific rooms.

    - If `room_id` is provided, get bookings for that room.
    - If `room_ids` is provided, get bookings for specified rooms.
    - If neither `room_id` nor `room_ids` is provided, get bookings for all rooms.
    - If both `room_id` and `room_ids` are provided, get bookings for all specified rooms.

    `include_red` only applies when getting all rooms and is `False` be default.
    """

    result = await operations.list_bookings(room_id, room_ids, start, end, include_red)
    return set_related_to_me(result, None if auth.matched == S2S else auth.user.email)


@router.get("/bookings/my")
async def my_bookings(
    auth: UserOrAiDep,
    start: Annotated[
        dtm.datetime | None, Query(description="Start date, if not provided, will be set to 7 days before current date")
    ] = None,
    end: Annotated[
        dtm.datetime | None, Query(description="End date, if not provided, will be set to 14 days after current date")
    ] = None,
) -> list[Booking]:
    start, end = operations.booking_window(start, end)
    bookings = await exchange_booking_repository.fetch_user_bookings(
        attendee_email=auth.user.email, start=start, end=end
    )
    return set_related_to_me(bookings, auth.user.email)


@router.post(
    "/bookings/",
    responses={
        400: {"description": "Start must be before end or invalid recurrence"},
        403: {"description": "Room declined the booking OR Invalid user OR Recurrence not allowed"},
        404: {
            "description": "Room not found OR Booking was removed during booking OR Room attendee not found in booking attendees"
        },
    },
)
async def create_booking(auth: BookingWriterDep, request: CreateBookingRequest) -> Booking:
    return await operations.create_booking(auth.user, request)


class AttendeeDetails(BaseModel):
    name: str | None
    email: str | None
    telegram_username: str | None
    is_staff: bool
    is_student: bool
    is_college: bool


@router.get(
    "/bookings/{outlook_booking_id:path}/get-attendee-details",
    responses={
        400: {"description": "Invalid email"},
        403: {"description": "Not a participant"},
        404: {"description": "Booking not found OR details not found"},
    },
)
async def get_attendee_details(
    outlook_booking_id: str,
    user_email: EmailStr,
    accounts: AccountsDep,
    auth: UserOrTvDep,
) -> AttendeeDetails:
    room = tv_room(auth)
    if not user_email.endswith(("@innopolis.university", "@innopolis.ru")):
        raise HTTPException(400, "Invalid email")
    booking = await exchange_booking_repository.get_booking(item_id=outlook_booking_id)
    if booking is None:
        raise HTTPException(404, "Booking not found")
    attendees = get_emails_to_attendees_index(booking).keys()
    operations.require_booking_participant(room.resource_email if room else auth.user.email, attendees)
    if user_email.casefold() not in map(str.casefold, attendees):
        raise HTTPException(404, "Attendee not found")

    searched_user = await accounts.get_user(email=user_email.casefold())

    if searched_user is None:
        raise HTTPException(404, "Details not found")

    return AttendeeDetails(
        name=searched_user.innopolis_info.name,
        email=searched_user.innopolis_info.email,
        telegram_username=searched_user.telegram_info.username if searched_user.telegram_info else None,
        is_staff=searched_user.innopolis_info.is_staff,
        is_student=searched_user.innopolis_info.is_student,
        is_college=searched_user.innopolis_info.is_college,
    )


@router.get(
    "/bookings/by-entry-id/{outlook_entry_id:path}",
    responses={404: {"description": "Booking not found OR Room attendee not found in booking attendees"}},
)
async def get_booking_by_entry_id(
    auth: UserOrTvDep,
    outlook_entry_id: str,
    room_id: str,
) -> Booking:
    display = tv_room(auth)
    if display is not None and display.id != room_id:
        raise HTTPException(403, "TV can only access its own room")
    room = room_repository.get_by_id(room_id=room_id)
    if room is None:
        raise HTTPException(404, "Room not found")

    booking = await exchange_booking_repository.get_booking_by_entry_id(
        outlook_entry_id=outlook_entry_id,
        room=room,
    )
    if booking is None:
        raise HTTPException(404, "Booking not found")

    if display is None:
        return set_related_to_me(booking, auth.user.email)
    return booking


@router.delete(
    "/bookings/by-entry-id/{outlook_entry_id:path}",
    status_code=200,
    responses={
        200: {"description": "Canceled successfully"},
        403: {"description": "You are not the participant of the booking"},
        404: {"description": "Booking not found OR Room not found"},
    },
)
async def delete_booking_by_entry_id(
    auth: UserDep,
    outlook_entry_id: str,
    room_id: str,
) -> None:
    room = room_repository.get_by_id(room_id=room_id)
    if room is None:
        raise HTTPException(404, "Room not found")

    calendar_item = await exchange_booking_repository.get_calendar_item_by_entry_id(
        outlook_entry_id=outlook_entry_id,
        room=room,
    )
    if calendar_item is None:
        raise HTTPException(404, "Booking not found")

    operations.require_booking_participant(auth.user.email, get_emails_to_attendees_index(calendar_item).keys())

    canceled = await exchange_booking_repository.cancel_booking(calendar_item, email=auth.user.email)
    if not canceled:
        raise HTTPException(404, "Booking not found")


@router.get(
    "/bookings/{outlook_booking_id:path}",
    responses={404: {"description": "Booking not found OR Room attendee not found in booking attendees"}},
)
async def get_booking(outlook_booking_id: str, auth: UserOrAiDep) -> Booking:
    item = await exchange_booking_repository.get_booking(outlook_booking_id)
    if item is None:
        raise HTTPException(404, "Booking not found")
    booking = calendar_item_to_booking(item)
    if booking is None:
        raise HTTPException(404, "Room attendee not found in booking attendees")
    return set_related_to_me(booking, auth.user.email)


@router.patch(
    "/bookings/{outlook_booking_id:path}",
    responses={
        400: {"description": "Invalid booking"},
        403: {"description": "You are not the participant of the booking OR Invalid user"},
        404: {"description": "Booking not found OR Room attendee not found in booking attendees"},
    },
)
async def update_booking(outlook_booking_id: str, auth: BookingEditorDep, request: PatchBookingRequest) -> Booking:
    return await operations.update_booking(outlook_booking_id, auth.user, request)


@router.delete(
    "/bookings/{outlook_booking_id:path}",
    status_code=200,
    responses={
        200: {"description": "Deleted successfully"},
        403: {"description": "You are not the participant of the booking"},
        404: {"description": "Booking not found"},
    },
)
async def delete_booking(auth: BookingWriterDep, outlook_booking_id: str) -> None:
    await operations.cancel_booking(auth.user, outlook_booking_id, own_only=auth.via_ai)
