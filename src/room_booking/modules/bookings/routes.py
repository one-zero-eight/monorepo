"""Room bookings. AI clients see busy times for other users and can cancel only their own bookings."""

__all__ = ["router"]

import datetime as dtm
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, EmailStr

from src.accounts_runtime import AccountsDep
from src.logging_ import logger
from src.room_booking.dependencies import UserOrAiAuthDep, VerifiedDep, VerifiedOrRoomTvDep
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
    auth: UserOrAiAuthDep,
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
    return [
        operations.project_booking(booking, auth.user.email, hide_unrelated=auth.caller is not None)
        for booking in result
    ]


@router.get("/bookings/my")
async def my_bookings(
    auth: UserOrAiAuthDep,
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
    return [
        operations.project_booking(booking, auth.user.email, hide_unrelated=auth.caller is not None)
        for booking in bookings
    ]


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
async def create_booking(auth: UserOrAiAuthDep, request: CreateBookingRequest) -> Booking:
    result = await operations.create_booking(auth.user, request)
    if auth.caller is None:
        return result
    return operations.project_booking(result, auth.user.email, hide_unrelated=True)


class AttendeeDetails(BaseModel):
    name: str | None
    email: str | None
    telegram_username: str | None
    is_staff: bool
    is_student: bool
    is_college: bool


@router.get(
    "/bookings/{outlook_booking_id:path}/get-attendee-details",
    responses={400: {"description": "Invalid email"}, 404: {"description": "Booking not found OR details not found"}},
)
async def get_attendee_details(
    outlook_booking_id: str,
    user_email: EmailStr,
    accounts: AccountsDep,
    auth: VerifiedOrRoomTvDep,
) -> AttendeeDetails:
    identification = auth.user.email if auth.user is not None else auth.room.resource_email if auth.room else None
    logger.info(f"{identification=} trying to get attendee details for {user_email} in booking {outlook_booking_id}")
    if not (user_email.endswith(("@innopolis.university", "@innopolis.ru"))):
        logger.warning(
            f"{identification=} trying to get attendee details for {user_email} in booking {outlook_booking_id} but email is not from Innopolis University"
        )
        raise HTTPException(400, "Invalid email")

    searched_user = await accounts.get_user(email=user_email)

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
    auth: VerifiedOrRoomTvDep,
    outlook_entry_id: str,
    room_id: str,
) -> Booking:
    room = room_repository.get_by_id(room_id=room_id)
    if room is None:
        raise HTTPException(404, "Room not found")

    booking = await exchange_booking_repository.get_booking_by_entry_id(
        outlook_entry_id=outlook_entry_id,
        room=room,
    )
    if booking is None:
        raise HTTPException(404, "Booking not found")

    if auth.user is not None:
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
    user: VerifiedDep,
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

    if user.email not in get_emails_to_attendees_index(calendar_item):
        raise HTTPException(403, "You are not the participant of the booking")

    canceled = await exchange_booking_repository.cancel_booking(calendar_item, email=user.email)
    if not canceled:
        raise HTTPException(404, "Booking not found")


@router.get(
    "/bookings/{outlook_booking_id:path}",
    responses={404: {"description": "Booking not found OR Room attendee not found in booking attendees"}},
)
async def get_booking(outlook_booking_id: str, auth: UserOrAiAuthDep) -> Booking:
    item = await exchange_booking_repository.get_booking(outlook_booking_id)
    if item is None:
        raise HTTPException(404, "Booking not found")
    booking = calendar_item_to_booking(item)
    if booking is None:
        raise HTTPException(404, "Room attendee not found in booking attendees")
    if auth.caller is not None and auth.user.email not in get_emails_to_attendees_index(item):
        raise HTTPException(403, "Booking is not related to this actor")
    return operations.project_booking(booking, auth.user.email, hide_unrelated=auth.caller is not None)


@router.patch(
    "/bookings/{outlook_booking_id:path}",
    responses={
        400: {"description": "Invalid booking"},
        403: {"description": "You are not the participant of the booking OR Invalid user"},
        404: {"description": "Booking not found OR Room attendee not found in booking attendees"},
    },
)
async def update_booking(outlook_booking_id: str, user: VerifiedDep, request: PatchBookingRequest) -> Booking:
    return await operations.update_booking(outlook_booking_id, user, request)


@router.delete(
    "/bookings/{outlook_booking_id:path}",
    status_code=200,
    responses={
        200: {"description": "Deleted successfully"},
        403: {"description": "You are not the participant of the booking"},
        404: {"description": "Booking not found"},
    },
)
async def delete_booking(auth: UserOrAiAuthDep, outlook_booking_id: str) -> None:
    await operations.cancel_booking(auth.user, outlook_booking_id, own_only=auth.caller is not None)
