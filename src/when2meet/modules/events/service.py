"""Manage meetings, participant availability and room reservations."""

import asyncio
import datetime as dtm
from typing import cast

from beanie.odm.queries.update import UpdateResponse
from fastapi import HTTPException, status

from src.clients.room_booking import CreateBookingRequest, PatchBookingRequest
from src.logging_ import logger
from src.when2meet.mongo import Event, Participant
from src.when2meet.room_booking import RoomBookings

from . import events_repo
from .archive import archive_state, calculate_archive_after
from .schemas import (
    AvailableRoom,
    BookedRoom,
    BookRoomRequest,
    EventUpdate,
    MeetingTime,
    ParticipantUpdate,
    RoomBookingBooking,
    RoomBookingCanBook,
)
from .views import room_view


def _booking_overlaps(booking: RoomBookingBooking, start: dtm.datetime, end: dtm.datetime) -> bool:
    return booking.start < end and booking.end > start


def _selected_time_for_room_booking(event: Event) -> tuple[dtm.datetime, dtm.datetime]:
    if event.selected_time is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Selected meeting time is not set")
    return event.selected_time.start_datetime, event.selected_time.end_datetime


async def _get_available_rooms_for_time(
    start: dtm.datetime,
    end: dtm.datetime,
    *,
    rooms_api: RoomBookings,
) -> list[AvailableRoom]:
    rooms = await rooms_api.list_rooms()
    can_book_results = await asyncio.gather(
        *[rooms_api.can_book(room.id, start, end) for room in rooms],
        return_exceptions=True,
    )
    if rooms and all(isinstance(result, BaseException) for result in can_book_results):
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="Room Booking API returned an error")

    bookable_rooms = [
        room
        for room, result in zip(rooms, can_book_results, strict=True)
        if isinstance(result, RoomBookingCanBook) and result.can_book
    ]
    if not bookable_rooms:
        return []

    bookings = await rooms_api.list_bookings(
        [room.id for room in bookable_rooms],
        start=start,
        end=end,
    )
    busy_room_ids = {booking.room_id for booking in bookings if _booking_overlaps(booking, start, end)}

    return [room_view(room) for room in bookable_rooms if room.id not in busy_room_ids]


async def _book_room(
    event: Event,
    room_id: str,
    booking_title: str | None,
    *,
    rooms_api: RoomBookings,
) -> BookedRoom:
    start, end = _selected_time_for_room_booking(event)

    can_book = await rooms_api.can_book(room_id, start, end)
    if not can_book.can_book:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=can_book.reason_why_cannot or "Room is unavailable for the selected meeting time",
        )

    booking = await rooms_api.create(
        CreateBookingRequest(
            room_id=room_id,
            title=booking_title if booking_title is not None else event.name,
            start=start,
            end=end,
            participant_emails=None,
            recurrence=None,
            categories=["When2Meet"],
            description="Booked for When2Meet meeting",
        ),
    )
    return BookedRoom(
        room_id=booking.room_id,
        outlook_booking_id=booking.outlook_booking_id,
        outlook_entry_id=booking.outlook_entry_id,
    )


def _manageable_booking_id(booked_room: BookedRoom) -> str:
    if booked_room.outlook_booking_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Stored room booking cannot be managed",
        )
    return booked_room.outlook_booking_id


async def _cancel_room_booking(booked_room: BookedRoom, *, rooms_api: RoomBookings) -> None:
    try:
        await rooms_api.cancel(_manageable_booking_id(booked_room))
    except HTTPException as exc:
        if exc.status_code != status.HTTP_404_NOT_FOUND:
            raise


async def _update_room_booking(
    event: Event,
    *,
    rooms_api: RoomBookings,
    selected_time: bool,
    booking_title: str | None,
) -> BookedRoom:
    if event.booked_room is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Room is not booked for this meeting")
    start, end = _selected_time_for_room_booking(event)

    booking = await rooms_api.update(
        _manageable_booking_id(event.booked_room),
        PatchBookingRequest(
            title=booking_title,
            start=start if selected_time else None,
            end=end if selected_time else None,
        ),
    )
    return BookedRoom(
        room_id=booking.room_id,
        outlook_booking_id=booking.outlook_booking_id,
        outlook_entry_id=booking.outlook_entry_id,
    )


async def _acquire_room_booking_lock(event: Event, require_unbooked: bool = True) -> bool:
    filters: list[object] = [
        Event.id == event.id,
        {"$or": [{"room_booking_in_progress": False}, {"room_booking_in_progress": {"$exists": False}}]},
    ]
    if require_unbooked:
        filters.append({"booked_room": None})

    result = await Event.find_one(*filters).update(
        {"$set": {"room_booking_in_progress": True}},
        response_type=UpdateResponse.UPDATE_RESULT,
    )
    return result is not None and result.modified_count == 1


async def _release_room_booking_lock(event: Event) -> None:
    await Event.find_one(Event.id == event.id).update({"$set": {"room_booking_in_progress": False}})


async def _save_booked_room(event: Event, booked_room: BookedRoom) -> Event:
    updated_event = await Event.find_one(
        Event.id == event.id,
        {"booked_room": None},
        {"room_booking_in_progress": True},
    ).update(
        {
            "$set": {
                "booked_room": booked_room.model_dump(),
                "room_booking_in_progress": False,
            }
        },
        response_type=UpdateResponse.NEW_DOCUMENT,
    )
    if updated_event is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Room is already booked for this meeting",
        )
    return updated_event


async def _replace_booked_room(event: Event, booked_room: BookedRoom | None) -> Event:
    updated_event = await Event.find_one(
        Event.id == event.id,
        {"room_booking_in_progress": True},
    ).update(
        {
            "$set": {
                "booked_room": booked_room.model_dump() if booked_room is not None else None,
                "room_booking_in_progress": False,
            }
        },
        response_type=UpdateResponse.NEW_DOCUMENT,
    )
    if updated_event is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Room booking is already being changed for this meeting",
        )
    return updated_event


async def _require_room_booking_lock(event: Event, require_unbooked: bool, detail: str) -> None:
    if await _acquire_room_booking_lock(event, require_unbooked=require_unbooked):
        return
    raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail)


async def _locked_event_with_booked_room(event: Event) -> Event:
    locked_event = await Event.get(event.id)
    if locked_event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    if locked_event.booked_room is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Room is not booked for this meeting")
    return locked_event


async def _update_meeting_room_booking(
    event: Event,
    event_update: EventUpdate,
    *,
    rooms_api: RoomBookings,
    update_booking_time: bool,
) -> Event:
    await _require_room_booking_lock(
        event,
        require_unbooked=False,
        detail="Room booking is already being changed for this meeting",
    )

    try:
        locked_event = await _locked_event_with_booked_room(event)
        for field_name in event_update.model_fields_set:
            setattr(locked_event, field_name, getattr(event_update, field_name))
        locked_event.archive_after = calculate_archive_after(locked_event.slots, locked_event.selected_time)
        if update_booking_time:
            try:
                locked_event.booked_room = await _update_room_booking(
                    locked_event,
                    selected_time=True,
                    booking_title=None,
                    rooms_api=rooms_api,
                )
            except HTTPException as exc:
                if exc.status_code != status.HTTP_404_NOT_FOUND:
                    raise
                locked_event.booked_room = None
        locked_event.room_booking_in_progress = False
        return await locked_event.save()
    except Exception:
        await _release_room_booking_lock(event)
        raise


async def _book_meeting_room(
    event: Event,
    room_id: str,
    booking_title: str | None,
    *,
    rooms_api: RoomBookings,
) -> Event:
    await _require_room_booking_lock(
        event,
        require_unbooked=True,
        detail="Room booking is already in progress for this meeting",
    )

    try:
        booked_room = await _book_room(event, room_id, booking_title, rooms_api=rooms_api)
    except Exception:
        await _release_room_booking_lock(event)
        raise

    return await _save_booked_room(event, booked_room)


async def _change_meeting_room(
    event: Event,
    room_id: str,
    booking_title: str | None,
    *,
    rooms_api: RoomBookings,
) -> Event:
    await _require_room_booking_lock(
        event,
        require_unbooked=False,
        detail="Room booking is already being changed for this meeting",
    )

    new_booked_room: BookedRoom | None = None
    try:
        locked_event = await _locked_event_with_booked_room(event)
        old_booked_room = cast(BookedRoom, locked_event.booked_room)
        new_booked_room = await _book_room(locked_event, room_id, booking_title, rooms_api=rooms_api)
        await _cancel_room_booking(old_booked_room, rooms_api=rooms_api)
        return await _replace_booked_room(locked_event, new_booked_room)
    except Exception:
        if new_booked_room is not None:
            try:
                await _cancel_room_booking(new_booked_room, rooms_api=rooms_api)
            except HTTPException:
                logger.warning("Failed to roll back newly created Room Booking reservation", exc_info=True)
        await _release_room_booking_lock(event)
        raise


async def _update_meeting_room_booking_title(event: Event, booking_title: str, *, rooms_api: RoomBookings) -> Event:
    await _require_room_booking_lock(
        event,
        require_unbooked=False,
        detail="Room booking is already being changed for this meeting",
    )

    try:
        locked_event = await _locked_event_with_booked_room(event)
        try:
            locked_event.booked_room = await _update_room_booking(
                locked_event,
                selected_time=False,
                booking_title=booking_title,
                rooms_api=rooms_api,
            )
        except HTTPException as exc:
            if exc.status_code != status.HTTP_404_NOT_FOUND:
                raise
            locked_event.booked_room = None
        locked_event.room_booking_in_progress = False
        return await locked_event.save()
    except Exception:
        await _release_room_booking_lock(event)
        raise


async def _cancel_meeting_room(event: Event, *, rooms_api: RoomBookings) -> Event:
    await _require_room_booking_lock(
        event,
        require_unbooked=False,
        detail="Room booking is already being changed for this meeting",
    )

    try:
        locked_event = await _locked_event_with_booked_room(event)
        booked_room = cast(BookedRoom, locked_event.booked_room)
        await _cancel_room_booking(booked_room, rooms_api=rooms_api)
        return await _replace_booked_room(locked_event, None)
    except Exception:
        await _release_room_booking_lock(event)
        raise


async def _cancel_room_before_delete(event: Event, *, rooms_api: RoomBookings) -> None:
    if event.booked_room is None:
        return

    await _require_room_booking_lock(
        event,
        require_unbooked=False,
        detail="Room booking is already being changed for this meeting",
    )

    try:
        locked_event = await Event.get(event.id)
        if locked_event is not None and locked_event.booked_room is not None:
            await _cancel_room_booking(locked_event.booked_room, rooms_api=rooms_api)
            await Event.find_one(
                Event.id == event.id,
                {"room_booking_in_progress": True},
            ).update({"$set": {"booked_room": None}})
    except Exception:
        await _release_room_booking_lock(event)
        raise


async def get_meeting_or_404(meeting_ref: str) -> Event:
    event = await events_repo.read_by_ref(meeting_ref)
    if not event:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Meeting not found")
    return event


def _get_participant_or_404(event: Event, user_id: str) -> Participant:
    participant = next((p for p in event.participants if p.user_id == user_id), None)
    if not participant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Participant not found")
    return participant


def _ensure_owner(event: Event, user_id: str, action: str) -> None:
    if event.owner_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Only the owner can {action} the meeting",
        )


def _ensure_active(event: Event) -> None:
    is_archived, _ = archive_state(
        event.archive_after,
        event.manually_archived_at,
        dtm.datetime.now(dtm.UTC),
    )
    if is_archived:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Archived meeting cannot be modified",
        )


def _same_meeting_time(first: MeetingTime | None, second: MeetingTime | None) -> bool:
    if first is None or second is None:
        return first is second
    return (first.start_datetime, first.end_datetime) == (second.start_datetime, second.end_datetime)


def _ensure_can_delete_participant(event: Event, participant: Participant, user_id: str) -> None:
    if event.owner_id == user_id or participant.user_id == user_id:
        return

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Only the owner or the participant themselves can remove this participant",
    )


async def update_meeting(meeting_ref: str, uid: str, event_update: EventUpdate, rooms_api: RoomBookings) -> Event:
    event = await get_meeting_or_404(meeting_ref)
    _ensure_owner(event, uid, "update")
    _ensure_active(event)

    changed_fields = event_update.model_fields_set
    updates_booking_time = "selected_time" in changed_fields and not _same_meeting_time(
        event_update.selected_time, event.selected_time
    )
    if (
        updates_booking_time
        and event_update.selected_time is not None
        and event_update.selected_time.start_datetime <= dtm.datetime.now(dtm.UTC)
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "selected_time_in_past",
                "message": "Meeting start time must be in the future",
            },
        )
    updates_meeting_name = "name" in changed_fields and event_update.name != event.name
    if event.booked_room is not None and (updates_booking_time or updates_meeting_name):
        if event_update.selected_time is None and updates_booking_time:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot clear selected meeting time while a room is booked",
            )
        return await _update_meeting_room_booking(
            event,
            event_update,
            update_booking_time=updates_booking_time,
            rooms_api=rooms_api,
        )

    return await events_repo.update_event(event, event_update)


async def archive_meeting(meeting_ref: str, uid: str) -> Event:
    event = await get_meeting_or_404(meeting_ref)
    _ensure_owner(event, uid, "archive")

    now = dtm.datetime.now(dtm.UTC)
    is_archived, _ = archive_state(event.archive_after, event.manually_archived_at, now)
    if not is_archived:
        event = await events_repo.archive_event(event, now)
    return event


async def delete_meeting(meeting_ref: str, uid: str, rooms_api: RoomBookings) -> None:
    event = await get_meeting_or_404(meeting_ref)
    _ensure_owner(event, uid, "delete")

    try:
        await _cancel_room_before_delete(event, rooms_api=rooms_api)
        await events_repo.delete_event(event)
    finally:
        await _release_room_booking_lock(event)


async def update_participant(meeting_ref: str, uid: str, participant_in: ParticipantUpdate) -> Event:
    event = await get_meeting_or_404(meeting_ref)
    _ensure_active(event)

    return await events_repo.update_participant(event, participant_in, user_id=uid)


async def delete_participant(meeting_ref: str, uid: str, user_id: str) -> Event:
    event = await get_meeting_or_404(meeting_ref)
    participant = _get_participant_or_404(event, user_id)
    _ensure_can_delete_participant(event, participant, uid)
    _ensure_active(event)

    return await events_repo.delete_participant(event, user_id)


async def book_room_for_meeting(
    meeting_ref: str, uid: str, request_body: BookRoomRequest, rooms_api: RoomBookings
) -> Event:
    event = await get_meeting_or_404(meeting_ref)
    _ensure_owner(event, uid, "book a room for")
    _ensure_active(event)
    if event.selected_time is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Selected meeting time is not set")
    if event.booked_room is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Room is already booked for this meeting",
        )

    event = await _book_meeting_room(
        event,
        request_body.room_id,
        request_body.title,
        rooms_api=rooms_api,
    )
    return event


async def change_room_for_meeting(
    meeting_ref: str, uid: str, request_body: BookRoomRequest, rooms_api: RoomBookings
) -> Event:
    event = await get_meeting_or_404(meeting_ref)
    _ensure_owner(event, uid, "change the booked room for")
    _ensure_active(event)
    if event.booked_room is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Room is not booked for this meeting")
    if event.selected_time is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Selected meeting time is not set")
    if event.booked_room.room_id == request_body.room_id:
        if request_body.title is not None:
            event = await _update_meeting_room_booking_title(
                event,
                request_body.title,
                rooms_api=rooms_api,
            )
        return event

    event = await _change_meeting_room(
        event,
        request_body.room_id,
        request_body.title,
        rooms_api=rooms_api,
    )
    return event


async def cancel_room_for_meeting(meeting_ref: str, uid: str, rooms_api: RoomBookings) -> Event:
    event = await get_meeting_or_404(meeting_ref)
    _ensure_owner(event, uid, "cancel the booked room for")
    _ensure_active(event)
    if event.booked_room is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Room is not booked for this meeting")

    return await _cancel_meeting_room(event, rooms_api=rooms_api)


async def get_available_rooms(meeting_ref: str, uid: str, rooms_api: RoomBookings) -> list[AvailableRoom]:
    event = await get_meeting_or_404(meeting_ref)
    _ensure_owner(event, uid, "select rooms for")
    start, end = _selected_time_for_room_booking(event)

    return await _get_available_rooms_for_time(
        start=start,
        end=end,
        rooms_api=rooms_api,
    )
