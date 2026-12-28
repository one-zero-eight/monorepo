"""Create meetings, collect availability and reserve rooms."""

import datetime as dtm
from typing import Annotated

from fastapi import APIRouter, Query, status
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute

from src.accounts_runtime import AccountsDep
from src.auth import UserDep
from src.when2meet import room_booking
from src.when2meet.dependencies import UserOrAiDep
from src.when2meet.room_booking import RoomBookingsDep

from . import events_repo, service, views
from .schemas import (
    AvailableRoom,
    BookRoomRequest,
    EventCreate,
    EventSummary,
    EventUpdate,
    EventView,
    MeetingStatus,
    ParticipantUpdate,
)

router = APIRouter(
    prefix="/meetings",
    tags=["Meetings"],
    route_class=AutoDeriveResponsesAPIRoute,
)


@router.get(
    "/",
    responses={
        status.HTTP_200_OK: {"description": "List of meetings owned by the user"},
    },
)
async def get_my_meetings(
    auth: UserOrAiDep,
    meeting_status: Annotated[MeetingStatus, Query(alias="status")] = MeetingStatus.ACTIVE,
) -> list[EventSummary]:
    """Get meetings owned by the authenticated user."""
    events = await events_repo.get_my_events(auth.user.uid, meeting_status, dtm.datetime.now(dtm.UTC))
    return [views.event_summary(event) for event in events]


@router.post(
    "/",
    responses={
        status.HTTP_201_CREATED: {"description": "New meeting is created"},
    },
    status_code=status.HTTP_201_CREATED,
)
async def create_meeting(event_in: EventCreate, auth: UserOrAiDep) -> EventView:
    """Create a new meeting with time slots."""
    event = await events_repo.create(event_in, owner_id=auth.user.uid)
    return views.event_view(event, [])


@router.get(
    "/participating",
    responses={
        status.HTTP_200_OK: {"description": "List of meetings where the user is a participant"},
    },
)
async def get_participating_meetings(
    auth: UserOrAiDep,
    meeting_status: Annotated[MeetingStatus, Query(alias="status")] = MeetingStatus.ACTIVE,
) -> list[EventSummary]:
    """Get meetings where the authenticated user is a participant."""
    events = await events_repo.get_participating_events(
        auth.user.uid,
        meeting_status,
        dtm.datetime.now(dtm.UTC),
    )
    return [views.event_summary(event) for event in events]


@router.get(
    "/{meeting_ref}",
    responses={
        status.HTTP_200_OK: {"description": "Meeting info"},
        status.HTTP_404_NOT_FOUND: {"description": "Meeting not found"},
    },
)
async def get_meeting(meeting_ref: str, _: UserOrAiDep, accounts: AccountsDep) -> EventView:
    """Get meeting details and participants' availability."""
    event = await service.get_meeting_or_404(meeting_ref)
    return await views.full_event_view(event, accounts)


@router.patch(
    "/{meeting_ref}",
    responses={
        status.HTTP_200_OK: {"description": "Meeting updated"},
        status.HTTP_400_BAD_REQUEST: {
            "description": "Selected meeting start must be in the future; cannot clear selected time while a room is booked",
            "content": {
                "application/json": {
                    "examples": {
                        "selected_time_in_past": {
                            "value": {
                                "detail": {
                                    "code": "selected_time_in_past",
                                    "message": "Meeting start time must be in the future",
                                }
                            }
                        }
                    }
                }
            },
        },
        status.HTTP_403_FORBIDDEN: {"description": "Not an owner"},
        status.HTTP_404_NOT_FOUND: {"description": "Meeting not found"},
        status.HTTP_409_CONFLICT: {"description": "Meeting is archived or its room booking is being changed"},
    },
)
async def update_meeting(
    meeting_ref: str, event_update: EventUpdate, auth: UserDep, accounts: AccountsDep, room_bookings: RoomBookingsDep
) -> EventView:
    """Update meeting details (owner only)."""
    event = await service.update_meeting(meeting_ref, auth.user.uid, event_update, room_bookings)
    return await views.full_event_view(event, accounts)


@router.post(
    "/{meeting_ref}/archive",
    responses={
        status.HTTP_200_OK: {"description": "Meeting archived"},
        status.HTTP_403_FORBIDDEN: {"description": "Not an owner"},
        status.HTTP_404_NOT_FOUND: {"description": "Meeting not found"},
    },
)
async def archive_meeting(meeting_ref: str, auth: UserDep, accounts: AccountsDep) -> EventView:
    """Archive a meeting manually (owner only)."""
    event = await service.archive_meeting(meeting_ref, auth.user.uid)
    return await views.full_event_view(event, accounts)


@router.delete(
    "/{meeting_ref}",
    responses={
        status.HTTP_204_NO_CONTENT: {"description": "Meeting deleted"},
        status.HTTP_403_FORBIDDEN: {"description": "Not an owner"},
        status.HTTP_404_NOT_FOUND: {"description": "Meeting not found"},
        status.HTTP_409_CONFLICT: {"description": "Room booking is already being changed for this meeting"},
    },
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_meeting(meeting_ref: str, auth: UserDep, room_bookings: RoomBookingsDep) -> None:
    """Delete a meeting (owner only)."""
    event = await service.get_owned_meeting(meeting_ref, auth.user.uid, "delete")
    await room_booking.delete_meeting(event, auth.user.uid, room_bookings)


@router.put(
    "/{meeting_ref}/participants",
    responses={
        status.HTTP_200_OK: {"description": "Participant availability updated"},
        status.HTTP_404_NOT_FOUND: {"description": "Meeting not found"},
        status.HTTP_409_CONFLICT: {"description": "Meeting is archived"},
    },
)
async def update_participant(
    meeting_ref: str, participant_in: ParticipantUpdate, auth: UserOrAiDep, accounts: AccountsDep
) -> EventView:
    """Add or update a participant's availability for a meeting."""
    event = await service.update_participant(meeting_ref, auth.user.uid, participant_in)
    return await views.full_event_view(event, accounts)


@router.delete(
    "/{meeting_ref}/participants/{user_id}",
    responses={
        status.HTTP_200_OK: {"description": "Participant removed"},
        status.HTTP_403_FORBIDDEN: {"description": "Not allowed to remove this participant"},
        status.HTTP_404_NOT_FOUND: {"description": "Meeting or participant not found"},
        status.HTTP_409_CONFLICT: {"description": "Meeting is archived"},
    },
)
async def delete_participant(meeting_ref: str, user_id: str, auth: UserDep, accounts: AccountsDep) -> EventView:
    """Remove a participant from a meeting (owner or the participant themselves)."""
    event = await service.delete_participant(meeting_ref, auth.user.uid, user_id)
    return await views.full_event_view(event, accounts)


@router.post(
    "/{meeting_ref}/book-room",
    responses={
        status.HTTP_200_OK: {"description": "Room booked for the meeting"},
        status.HTTP_400_BAD_REQUEST: {"description": "Selected meeting time is not set or room is unavailable"},
        status.HTTP_403_FORBIDDEN: {"description": "Not an owner or room booking is forbidden"},
        status.HTTP_404_NOT_FOUND: {"description": "Meeting or room not found"},
        status.HTTP_409_CONFLICT: {"description": "Meeting is archived or already has a booked room"},
    },
)
async def book_room_for_meeting(
    meeting_ref: str,
    request_body: BookRoomRequest,
    auth: UserDep,
    accounts: AccountsDep,
    room_bookings: RoomBookingsDep,
) -> EventView:
    """Book a room for the meeting's selected time window (owner only)."""
    event = await service.get_owned_meeting(meeting_ref, auth.user.uid, "book a room for")
    event = await room_booking.book_room_for_meeting(event, auth.user.uid, request_body, room_bookings)
    return await views.full_event_view(event, accounts)


@router.patch(
    "/{meeting_ref}/book-room",
    responses={
        status.HTTP_200_OK: {"description": "Booked room changed for the meeting"},
        status.HTTP_400_BAD_REQUEST: {
            "description": "Room is not booked, selected time is not set, or room is unavailable"
        },
        status.HTTP_403_FORBIDDEN: {"description": "Not an owner or room booking is forbidden"},
        status.HTTP_404_NOT_FOUND: {"description": "Meeting, booking, or room not found"},
        status.HTTP_409_CONFLICT: {"description": "Meeting is archived or its room booking is being changed"},
    },
)
async def change_room_for_meeting(
    meeting_ref: str,
    request_body: BookRoomRequest,
    auth: UserDep,
    accounts: AccountsDep,
    room_bookings: RoomBookingsDep,
) -> EventView:
    """Change the booked room for a meeting (owner only)."""
    event = await service.get_owned_meeting(meeting_ref, auth.user.uid, "change the booked room for")
    event = await room_booking.change_room_for_meeting(event, auth.user.uid, request_body, room_bookings)
    return await views.full_event_view(event, accounts)


@router.delete(
    "/{meeting_ref}/book-room",
    responses={
        status.HTTP_200_OK: {"description": "Booked room canceled for the meeting"},
        status.HTTP_400_BAD_REQUEST: {"description": "Room is not booked for this meeting"},
        status.HTTP_403_FORBIDDEN: {"description": "Not an owner or room booking is forbidden"},
        status.HTTP_404_NOT_FOUND: {"description": "Meeting or booking not found"},
        status.HTTP_409_CONFLICT: {"description": "Meeting is archived or its room booking is being changed"},
    },
)
async def cancel_room_for_meeting(
    meeting_ref: str, auth: UserDep, accounts: AccountsDep, room_bookings: RoomBookingsDep
) -> EventView:
    """Cancel the booked room for a meeting (owner only)."""
    event = await service.get_owned_meeting(meeting_ref, auth.user.uid, "cancel the booked room for")
    event = await room_booking.cancel_room_for_meeting(event, auth.user.uid, room_bookings)
    return await views.full_event_view(event, accounts)


@router.get(
    "/{meeting_ref}/available-rooms",
    responses={
        status.HTTP_200_OK: {"description": "Rooms available for the selected meeting time"},
        status.HTTP_403_FORBIDDEN: {"description": "Not an owner"},
        status.HTTP_400_BAD_REQUEST: {"description": "Selected meeting time is not set"},
        status.HTTP_404_NOT_FOUND: {"description": "Meeting not found"},
    },
)
async def get_available_rooms(
    meeting_ref: str,
    auth: UserDep,
    room_bookings: RoomBookingsDep,
) -> list[AvailableRoom]:
    """Get rooms free and bookable by the verified meeting organizer (owner only)."""
    event = await service.get_owned_meeting(meeting_ref, auth.user.uid, "select rooms for")
    return await room_booking.get_available_rooms(event, auth.user.uid, room_bookings)
