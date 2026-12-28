import datetime as dtm
import re
import secrets
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from beanie import PydanticObjectId
from beanie.odm.queries.update import UpdateResponse
from fastapi import HTTPException

from src.when2meet.mongo import Event, Participant

from .archive import calculate_archive_after
from .schemas import BookedRoom, EventCreate, EventUpdate, MeetingStatus, ParticipantUpdate

OBJECT_ID_RE = re.compile(r"^[0-9a-f]{24}$")
SLUG_BYTES = 6
# Covers availability, reservation, cancellation and rollback, including upstream timeouts.
BOOKING_LOCK_TTL = dtm.timedelta(minutes=5)


async def generate_unique_slug() -> str:
    """Generate a short unique event slug."""
    while True:
        slug = secrets.token_urlsafe(SLUG_BYTES)
        if await Event.find_one(Event.slug == slug) is None:
            return slug


async def create(data: EventCreate, owner_id: str | None = None) -> Event:
    """Create a new event."""
    event = Event(
        **data.model_dump(),
        owner_id=owner_id,
        slug=await generate_unique_slug(),
        archive_after=calculate_archive_after(data.slots, selected_time=None),
    )
    return await event.insert()


async def read(event_id: PydanticObjectId) -> Event | None:
    """Get event by ID."""
    return await Event.get(event_id)


async def read_by_ref(event_ref: str) -> Event | None:
    """Get event by ObjectId or slug."""
    if OBJECT_ID_RE.fullmatch(event_ref):
        return await Event.get(PydanticObjectId(event_ref))
    return await Event.find_one(Event.slug == event_ref)


def _find_participant(event: Event, user_id: str) -> Participant | None:
    return next((participant for participant in event.participants if participant.user_id == user_id), None)


def _merge_availability_with_hidden_slots(
    existing_availability: list[dtm.datetime],
    new_availability: list[dtm.datetime],
    visible_slots: list[dtm.datetime],
) -> list[dtm.datetime]:
    visible_slots_set = set(visible_slots)
    hidden_availability = [slot for slot in existing_availability if slot not in visible_slots_set]
    return list(dict.fromkeys(hidden_availability + new_availability))


async def update_participant(event: Event, data: ParticipantUpdate, user_id: str) -> Event:
    """Update or add participant availability."""
    participant = _find_participant(event, user_id)
    if participant is None:
        added = await Event.find_one(Event.id == event.id, {"participants.user_id": {"$ne": user_id}}).update(
            {"$push": {"participants": Participant(user_id=user_id, availability=data.availability)}},
            response_type=UpdateResponse.NEW_DOCUMENT,
        )
        if added is not None:
            return added
        # A concurrent request may have just added this participant.

    availability = _merge_availability_with_hidden_slots(
        existing_availability=participant.availability if participant else [],
        new_availability=data.availability,
        visible_slots=event.slots,
    )
    updated = await Event.find_one(Event.id == event.id, {"participants.user_id": user_id}).update(
        {"$set": {"participants.$.availability": availability}}, response_type=UpdateResponse.NEW_DOCUMENT
    )
    if updated is None:
        raise HTTPException(404, "Meeting or participant not found")
    return updated


def _status_filter(meeting_status: MeetingStatus, now: dtm.datetime) -> dict[str, object]:
    if meeting_status == MeetingStatus.ACTIVE:
        return {
            "manually_archived_at": None,
            "archive_after": {"$gt": now},
        }
    return {
        "$or": [
            {"manually_archived_at": {"$exists": True}},
            {"archive_after": {"$lte": now}},
        ]
    }


async def get_my_events(owner_id: str, meeting_status: MeetingStatus, now: dtm.datetime) -> list[Event]:
    """Get events owned by the user."""
    return (
        await Event.find(Event.owner_id == owner_id, _status_filter(meeting_status, now)).sort("-created_at").to_list()
    )


async def get_participating_events(
    user_id: str,
    meeting_status: MeetingStatus,
    now: dtm.datetime,
) -> list[Event]:
    """Get events where the user is a participant but not the owner."""
    return (
        await Event.find(
            {"participants.user_id": user_id, "owner_id": {"$ne": user_id}},
            _status_filter(meeting_status, now),
        )
        .sort("-created_at")
        .to_list()
    )


def _booking_unlocked(now: dtm.datetime) -> dict:
    return {"$or": [{"room_booking_lock_until": None}, {"room_booking_lock_until": {"$lte": now}}]}


def _booking_lock_owned(event: Event) -> dict:
    return {"room_booking_lock_until": {"$eq": event.room_booking_lock_until, "$gt": dtm.datetime.now(dtm.UTC)}}


@asynccontextmanager
async def booking_lock(event: Event, *, creating: bool = False) -> AsyncGenerator[Event]:
    """Use the fresh document returned by the atomic lock acquisition, not the caller's snapshot."""
    now = dtm.datetime.now(dtm.UTC)
    filters: list[object] = [Event.id == event.id, _booking_unlocked(now)]
    if event.booked_room is None:
        # Never cancel a booking created between an unbooked meeting read and deletion.
        filters.append({"booked_room": None})
    locked = await Event.find_one(*filters).update(
        {"$set": {"room_booking_lock_until": now + BOOKING_LOCK_TTL}},
        response_type=UpdateResponse.NEW_DOCUMENT,
    )
    if locked is None:
        if not await Event.find_one(Event.id == event.id).exists():
            raise HTTPException(404, "Meeting not found")
        if creating:
            raise HTTPException(409, "Room booking is already in progress for this meeting")
        raise HTTPException(409, "Room booking is already being changed for this meeting")

    try:
        yield locked
    finally:
        # Successful writes release the lock atomically. On failure or cancellation, only release our own lease.
        if locked.room_booking_lock_until is not None:
            await Event.find_one(
                Event.id == locked.id, Event.room_booking_lock_until == locked.room_booking_lock_until
            ).update({"$unset": {"room_booking_lock_until": ""}})
            locked.room_booking_lock_until = None


def _event_changes(event: Event, data: EventUpdate) -> dict:
    changes = data.model_dump(exclude_unset=True)
    if "slots" in changes or "selected_time" in changes:
        slots = data.slots if data.slots is not None else event.slots
        selected_time = data.selected_time if "selected_time" in changes else event.selected_time
        changes["archive_after"] = calculate_archive_after(slots, selected_time)
    return changes


async def update_event(event: Event, data: EventUpdate) -> Event:
    filters: list[object] = [Event.id == event.id, _booking_unlocked(dtm.datetime.now(dtm.UTC))]
    if "selected_time" in data.model_fields_set and event.booked_room is None:
        # A booking made after our read must not be left at the old time.
        filters.append({"booked_room": None})
    updated = await Event.find_one(*filters).update(
        {"$set": _event_changes(event, data)}, response_type=UpdateResponse.NEW_DOCUMENT
    )
    if updated is None:
        raise HTTPException(409, "Room booking is already being changed for this meeting")
    return updated


async def save_booking(event: Event, room: BookedRoom | None, *, update: EventUpdate | None = None) -> Event:
    changes = _event_changes(event, update) if update is not None else {}
    changes["booked_room"] = room
    saved = await Event.find_one(Event.id == event.id, _booking_lock_owned(event)).update(
        {"$set": changes, "$unset": {"room_booking_lock_until": ""}},
        response_type=UpdateResponse.NEW_DOCUMENT,
    )
    if saved is None:
        raise HTTPException(409, "Room booking lock expired")
    event.room_booking_lock_until = None
    return saved


async def archive_event(event: Event, archived_at: dtm.datetime) -> Event:
    return await event.set({Event.manually_archived_at: archived_at})


async def clear_cancelled_booking(event: Event) -> None:
    """Persist the cancellation even if deleting the meeting fails later."""
    await Event.find_one(Event.id == event.id, _booking_lock_owned(event)).update({"$unset": {"booked_room": ""}})


async def delete_event(event: Event) -> None:
    result = await Event.find_one(Event.id == event.id, _booking_lock_owned(event)).delete()
    if not result or not result.deleted_count:
        raise HTTPException(409, "Room booking lock expired")
    event.room_booking_lock_until = None


async def delete_participant(event: Event, user_id: str) -> Event:
    """Remove a participant from an event."""
    updated = await Event.find_one(Event.id == event.id, {"participants.user_id": user_id}).update(
        {"$pull": {"participants": {"user_id": user_id}}}, response_type=UpdateResponse.NEW_DOCUMENT
    )
    if updated is None:
        raise HTTPException(404, "Participant not found")
    return updated
