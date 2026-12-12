"""Booking and room access rules shared by user and service routes."""

import datetime as dtm
from collections.abc import Collection
from hashlib import sha256
from typing import cast

import httpx
from fastapi import HTTPException

from src.auth import UserClaims
from src.inh_accounts_sdk import InNoHassleAccounts
from src.room_booking.modules.bookings.exchange_repository import exchange_booking_repository
from src.room_booking.modules.bookings.schemas import Booking, CreateBookingRequest, PatchBookingRequest
from src.room_booking.modules.bookings.service import (
    get_emails_to_attendees_index,
    get_first_room_from_emails,
    set_related_to_me,
)
from src.room_booking.modules.bookings.tz_utils import msk_timezone
from src.room_booking.modules.rooms.repository import room_repository
from src.room_booking.modules.rooms.schemas import CanBookResponse
from src.room_booking.modules.rules.service import can_book, can_use_recurrence


def booking_window(start: dtm.datetime | None, end: dtm.datetime | None) -> tuple[dtm.datetime, dtm.datetime]:
    today = dtm.datetime.now(msk_timezone).replace(hour=0, minute=0, second=0, microsecond=0)
    start = start if start is not None else today - dtm.timedelta(days=7)
    end = end if end is not None else today + dtm.timedelta(days=14)
    if start >= end:
        raise HTTPException(400, "Start must be before end")
    return start, end


async def list_bookings(
    room_id: str | None,
    room_ids: list[str] | None,
    start: dtm.datetime | None,
    end: dtm.datetime | None,
    include_red: bool,
) -> list[Booking]:
    start, end = booking_window(start, end)
    if not room_ids and not room_id:
        selected = [room.id for room in room_repository.get_all(include_red)]
    elif room_id and not room_ids:
        if room_repository.get_by_id(room_id) is None:
            raise HTTPException(404, "Room not found")
        selected = [room_id]
    elif room_id and room_ids:
        selected = [room_id, *room_ids] if room_id not in room_ids else room_ids
    elif room_ids:
        selected = room_ids
    else:
        raise AssertionError("Invalid room filters")
    return await exchange_booking_repository.get_bookings_for_certain_rooms(room_ids=selected, from_dt=start, to_dt=end)


async def create_booking(user: UserClaims, request: CreateBookingRequest) -> Booking:
    if request.start >= request.end:
        raise HTTPException(400, "Start must be before end")
    room = room_repository.get_by_id(room_id=request.room_id)
    if room is None:
        raise HTTPException(404, "Room not found")

    can, why = can_book(user=user, room=room, start=request.start, end=request.end)
    if not can:
        raise HTTPException(403, why)

    if request.recurrence is not None and not can_use_recurrence(email=user.email, user=user):
        raise HTTPException(403, "Recurrence is not allowed for your account")

    ews_recurrence = None
    if request.recurrence is not None:
        try:
            ews_recurrence = request.recurrence.to_exchangelib_recurrence()
        except ValueError as e:
            raise HTTPException(400, str(e))

    booking = await exchange_booking_repository.create_booking(
        room=room,
        start=request.start,
        end=request.end,
        title=request.title,
        organizer=user,
        participant_emails=request.participant_emails or [],
        recurrence=ews_recurrence,
        categories=request.categories,
        description=request.description,
    )
    return set_related_to_me(booking, user.email)


def require_booking_participant(email: str, attendee_emails: Collection[str]) -> None:
    if email not in attendee_emails:
        raise HTTPException(403, "You are not the participant of the booking")


async def update_booking(
    outlook_booking_id: str,
    user: UserClaims,
    request: PatchBookingRequest,
) -> Booking:
    booking = await exchange_booking_repository.get_booking(item_id=outlook_booking_id)

    if booking is None:
        raise HTTPException(404, "Booking not found")

    attendee_emails = get_emails_to_attendees_index(booking).keys()
    require_booking_participant(user.email, attendee_emails)

    room = get_first_room_from_emails(attendee_emails)
    if room is None:
        raise HTTPException(400, "Invalid booking")

    can, why = can_book(
        user=user,
        room=room,
        start=cast(dtm.datetime, request.start or booking.start),
        end=cast(dtm.datetime, request.end or booking.end),
        is_update=True,
    )
    if not can:
        raise HTTPException(403, why)

    booking = await exchange_booking_repository.update_booking(
        item_id=outlook_booking_id,
        new_start=request.start,
        new_end=request.end,
        new_title=request.title,
    )

    if booking is None:
        raise HTTPException(404, "Booking not found after update")

    return set_related_to_me(booking, user.email)


async def cancel_booking(user: UserClaims, outlook_booking_id: str, *, own_only: bool = False) -> None:
    booking = await exchange_booking_repository.get_booking(item_id=outlook_booking_id)
    if booking is None:
        raise HTTPException(404, "Booking not found")

    require_booking_participant(user.email, get_emails_to_attendees_index(booking).keys())

    if own_only and (not isinstance(booking.location, str) or not booking.location.endswith(f" ({user.email})")):
        raise HTTPException(403, "AI may only cancel bookings created by its actor")
    canceled = await exchange_booking_repository.cancel_booking(booking, email=user.email)
    if not canceled:
        raise HTTPException(404, "Booking not found")


async def get_user_bookings(
    accounts: InNoHassleAccounts,
    user_id: str,
    start: dtm.datetime | None = None,
    end: dtm.datetime | None = None,
) -> list[Booking]:
    start, end = booking_window(start, end)

    try:
        innohassle_user = await accounts.get_user(innohassle_id=user_id)
    except httpx.HTTPStatusError as e:
        raise HTTPException(e.response.status_code, e.response.json())

    if innohassle_user is None or innohassle_user.id != user_id:
        raise HTTPException(404, "User not found")

    bookings = await exchange_booking_repository.fetch_user_bookings(
        attendee_email=innohassle_user.innopolis_info.email,
        start=start,
        end=end,
    )
    return set_related_to_me(bookings, innohassle_user.innopolis_info.email)


async def can_book_room(
    room_id: str,
    user: UserClaims,
    start: dtm.datetime,
    end: dtm.datetime,
    is_update: bool = False,
) -> CanBookResponse:
    room = room_repository.get_by_id(room_id)
    if room is None:
        raise HTTPException(404, "Room not found")
    allowed, reason = can_book(user=user, room=room, start=start, end=end, is_update=is_update)
    return CanBookResponse(can_book=allowed, reason_why_cannot=reason)


def project_booking(booking: Booking, email: str, *, hide_unrelated: bool) -> Booking:
    result = set_related_to_me(booking.model_copy(deep=True), email)
    if not hide_unrelated or result.related_to_me is True:
        return result
    return Booking(
        room_id=booking.room_id,
        start=booking.start,
        end=booking.end,
        title="Busy",
        outlook_booking_id=None,
        outlook_entry_id=None,
        attendees=None,
        source=booking.source,
        source_item_id=sha256(booking.id.encode()).hexdigest(),
        busy_type=booking.busy_type,
        room_presence=booking.room_presence,
        checked_at=booking.checked_at,
        related_to_me=False,
    )
