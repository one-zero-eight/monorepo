"""Room Booking integration and reservation workflows for When2Meet."""

import asyncio
from dataclasses import dataclass
from typing import Annotated

import httpx
from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from src.auth.scopes import INNOHASSLE_USER_ID_HEADER
from src.clients.room_booking import (
    ApiError,
    CanBookResponse,
    ClientError,
    CreateBookingRequest,
    PatchBookingRequest,
    RoomBookingClient,
)
from src.common_fastapi import IntegrationDisabled, upstream_error
from src.logging_ import logger
from src.when2meet.modules.events import events_repo
from src.when2meet.modules.events.archive import ensure_active
from src.when2meet.modules.events.schemas import AvailableRoom, BookedRoom, BookRoomRequest, EventUpdate, MeetingTime
from src.when2meet.mongo import Event


@dataclass(frozen=True)
class RoomBookings:
    http: httpx.AsyncClient | None

    def bound_to_actor(self, uid: str) -> RoomBookingClient:
        if self.http is None:
            raise IntegrationDisabled("Room Booking")
        return RoomBookingClient(self.http, str(self.http.base_url), headers={INNOHASSLE_USER_ID_HEADER: uid})


async def get_room_bookings(request: Request) -> RoomBookings:
    return request.app.state.room_bookings


RoomBookingsDep = Annotated[RoomBookings, Depends(get_room_bookings)]


async def room_booking_error(request: Request, error: ApiError) -> Response:
    """Only booking writes can return user-facing rejection details."""
    response = error.response
    if (
        error.status_code not in (400, 403, 404)
        or not isinstance(response, httpx.Response)
        or response.request.method not in ("POST", "PATCH", "DELETE")
    ):
        return await upstream_error(request, error)
    try:
        data = response.json()
    except ValueError:
        data = "Room Booking API returned an error"
    detail = data.get("detail", data) if isinstance(data, dict) else data
    return JSONResponse({"detail": detail}, status_code=error.status_code)


def _selected_time(event: Event) -> MeetingTime:
    if event.selected_time is None:
        raise HTTPException(400, "Selected meeting time is not set")
    return event.selected_time


def _booked_room(event: Event) -> BookedRoom:
    if event.booked_room is None:
        raise HTTPException(400, "Room is not booked for this meeting")
    return event.booked_room


async def get_available_rooms(event: Event, uid: str, room_bookings: RoomBookings) -> list[AvailableRoom]:
    meeting_time = _selected_time(event)
    api = room_bookings.bound_to_actor(uid)
    start, end = meeting_time.start_datetime, meeting_time.end_datetime
    rooms = await api.rooms_rooms(include_red=True)
    results = await asyncio.gather(
        *(api.rooms_room_can_book_route(room.id, start, end) for room in rooms),
        return_exceptions=True,
    )
    # One failed room must not hide healthy rooms, but a total outage is not an empty schedule.
    failures = [result for result in results if isinstance(result, BaseException)]
    if rooms and len(failures) == len(rooms):
        raise failures[0]

    bookable = [
        room
        for room, result in zip(rooms, results, strict=True)
        if isinstance(result, CanBookResponse) and result.can_book
    ]
    if not bookable:
        return []
    bookings = await api.bookings_bookings(room_ids=[room.id for room in bookable], start=start, end=end)
    busy = {booking.room_id for booking in bookings if booking.start < end and booking.end > start}
    return [
        AvailableRoom(id=room.id, name=room.title, capacity=room.capacity, location=room.short_name)
        for room in bookable
        if room.id not in busy
    ]


async def _create_booking(
    api: RoomBookingClient, meeting_time: MeetingTime, request: BookRoomRequest, meeting_name: str
) -> BookedRoom:
    start, end = meeting_time.start_datetime, meeting_time.end_datetime
    check = await api.rooms_room_can_book_route(request.room_id, start, end)
    if not check.can_book:
        raise HTTPException(400, check.reason_why_cannot or "Room is unavailable for the selected meeting time")

    booking = await api.bookings_create_booking(
        CreateBookingRequest(
            room_id=request.room_id,
            title=request.title or meeting_name,
            start=start,
            end=end,
            participant_emails=None,
            recurrence=None,
            categories=["When2Meet"],
            description="Booked for When2Meet meeting",
        )
    )
    return BookedRoom.model_validate(booking, from_attributes=True)


def _booking_id(room: BookedRoom) -> str:
    if room.outlook_booking_id is None:
        raise HTTPException(400, "Stored room booking cannot be managed")
    return room.outlook_booking_id


async def _cancel_booking(api: RoomBookingClient, room: BookedRoom) -> None:
    try:
        await api.bookings_delete_booking(_booking_id(room))
    except ApiError as error:
        if error.status_code != 404:
            raise


async def _update_booking(
    api: RoomBookingClient, room: BookedRoom, *, meeting_time: MeetingTime | None = None, title: str | None = None
) -> BookedRoom | None:
    patch = PatchBookingRequest(
        title=title,
        start=meeting_time.start_datetime if meeting_time else None,
        end=meeting_time.end_datetime if meeting_time else None,
    )
    try:
        booking = await api.bookings_update_booking(_booking_id(room), patch)
    except ApiError as error:
        if error.status_code == 404:
            return None  # The upstream booking was removed; clear the meeting's reference.
        raise
    return BookedRoom.model_validate(booking, from_attributes=True)


async def reschedule_meeting(event: Event, uid: str, event_update: EventUpdate, room_bookings: RoomBookings) -> Event:
    meeting_time = event_update.selected_time
    if meeting_time is None:
        raise HTTPException(400, "Cannot clear selected meeting time while a room is booked")

    async with events_repo.booking_lock(event) as locked:
        ensure_active(locked)
        room = _booked_room(locked)
        updated = await _update_booking(room_bookings.bound_to_actor(uid), room, meeting_time=meeting_time)
        return await events_repo.save_booking(locked, updated, update=event_update)


async def delete_meeting(event: Event, uid: str, room_bookings: RoomBookings) -> None:
    async with events_repo.booking_lock(event) as locked:
        if locked.booked_room is not None:
            await _cancel_booking(room_bookings.bound_to_actor(uid), locked.booked_room)
            await events_repo.clear_cancelled_booking(locked)
        await events_repo.delete_event(locked)


async def book_room_for_meeting(
    event: Event, uid: str, request_body: BookRoomRequest, room_bookings: RoomBookings
) -> Event:
    async with events_repo.booking_lock(event, creating=True) as locked:
        ensure_active(locked)
        meeting_time = _selected_time(locked)
        if locked.booked_room is not None:
            raise HTTPException(409, "Room is already booked for this meeting")
        api = room_bookings.bound_to_actor(uid)
        room = await _create_booking(api, meeting_time, request_body, locked.name)
        return await events_repo.save_booking(locked, room)


async def change_room_for_meeting(
    event: Event, uid: str, request_body: BookRoomRequest, room_bookings: RoomBookings
) -> Event:
    async with events_repo.booking_lock(event) as locked:
        ensure_active(locked)
        current = _booked_room(locked)
        meeting_time = _selected_time(locked)
        if current.room_id == request_body.room_id:
            if request_body.title is None:
                return locked
            updated = await _update_booking(room_bookings.bound_to_actor(uid), current, title=request_body.title)
            return await events_repo.save_booking(locked, updated)

        api = room_bookings.bound_to_actor(uid)
        replacement = await _create_booking(api, meeting_time, request_body, locked.name)
        try:
            await _cancel_booking(api, current)
            return await events_repo.save_booking(locked, replacement)
        except Exception, asyncio.CancelledError:
            try:
                await _cancel_booking(api, replacement)
            except HTTPException, ClientError:
                logger.warning("Failed to roll back newly created Room Booking reservation", exc_info=True)
            raise


async def cancel_room_for_meeting(event: Event, uid: str, room_bookings: RoomBookings) -> Event:
    async with events_repo.booking_lock(event) as locked:
        ensure_active(locked)
        room = _booked_room(locked)
        await _cancel_booking(room_bookings.bound_to_actor(uid), room)
        return await events_repo.save_booking(locked, None)
