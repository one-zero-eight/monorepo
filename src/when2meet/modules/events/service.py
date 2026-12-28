"""Manage meetings and participant availability."""

import datetime as dtm

from fastapi import HTTPException

from src.when2meet import room_booking
from src.when2meet.mongo import Event

from . import events_repo
from .archive import archive_state, ensure_active
from .schemas import EventUpdate, MeetingTime, ParticipantUpdate


async def get_meeting_or_404(meeting_ref: str) -> Event:
    event = await events_repo.read_by_ref(meeting_ref)
    if event is None:
        raise HTTPException(404, "Meeting not found")
    return event


async def get_owned_meeting(meeting_ref: str, uid: str, action: str) -> Event:
    event = await get_meeting_or_404(meeting_ref)
    if event.owner_id != uid:
        raise HTTPException(403, f"Only the owner can {action} the meeting")
    return event


def _same_meeting_time(first: MeetingTime | None, second: MeetingTime | None) -> bool:
    if first is None or second is None:
        return first is second
    return (first.start_datetime, first.end_datetime) == (second.start_datetime, second.end_datetime)


async def update_meeting(
    meeting_ref: str, uid: str, event_update: EventUpdate, room_bookings: room_booking.RoomBookings
) -> Event:
    event = await get_owned_meeting(meeting_ref, uid, "update")
    ensure_active(event)
    meeting_time = event_update.selected_time
    if "selected_time" not in event_update.model_fields_set or _same_meeting_time(meeting_time, event.selected_time):
        return await events_repo.update_event(event, event_update)

    if meeting_time is not None and meeting_time.start_datetime <= dtm.datetime.now(dtm.UTC):
        raise HTTPException(
            400, {"code": "selected_time_in_past", "message": "Meeting start time must be in the future"}
        )
    if event.booked_room is None:
        return await events_repo.update_event(event, event_update)
    return await room_booking.reschedule_meeting(event, uid, event_update, room_bookings)


async def archive_meeting(meeting_ref: str, uid: str) -> Event:
    event = await get_owned_meeting(meeting_ref, uid, "archive")
    now = dtm.datetime.now(dtm.UTC)
    archived, _ = archive_state(event.archive_after, event.manually_archived_at, now)
    if archived:
        return event
    return await events_repo.archive_event(event, now)


async def update_participant(meeting_ref: str, uid: str, participant_in: ParticipantUpdate) -> Event:
    event = await get_meeting_or_404(meeting_ref)
    ensure_active(event)
    return await events_repo.update_participant(event, participant_in, user_id=uid)


async def delete_participant(meeting_ref: str, uid: str, user_id: str) -> Event:
    event = await get_meeting_or_404(meeting_ref)
    if not any(p.user_id == user_id for p in event.participants):
        raise HTTPException(404, "Participant not found")
    if uid not in (event.owner_id, user_id):
        raise HTTPException(403, "Only the owner or the participant themselves can remove this participant")
    ensure_active(event)
    return await events_repo.delete_participant(event, user_id)
