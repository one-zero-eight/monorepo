"""Meetings and availability. AI clients see only their own participant details. Archived meetings are read-only."""

import asyncio
import datetime as dtm
import json
from collections.abc import Awaitable
from typing import Annotated, cast

import httpx
from beanie.odm.queries.update import UpdateResponse
from fastapi import APIRouter, HTTPException, Query, status
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from pydantic import ValidationError

from src.accounts_runtime import AccountsDep
from src.auth import UserClaims
from src.auth.service_to_service import ServiceToServiceAuth
from src.clients.room_booking import (
    ApiError,
    CreateBookingRequest,
    PatchBookingRequest,
    ResponseValidationError,
    RoomBookingClient,
    TransportError,
)
from src.dependencies import INH_TOKEN_AUTH
from src.inh_accounts_sdk import InNoHassleAccounts
from src.logging_ import logger
from src.when2meet.config import settings
from src.when2meet.dependencies import UserOrAiAuthDep
from src.when2meet.mongo import Event, Participant

from . import events_repo
from .archive import archive_state, calculate_archive_after
from .schemas import (
    AvailableRoom,
    BookedRoom,
    BookRoomRequest,
    EventCreate,
    EventSummary,
    EventUpdate,
    EventView,
    MeetingStatus,
    MeetingTime,
    ParticipantUpdate,
    ParticipantView,
    RoomBookingBooking,
    RoomBookingCanBook,
    RoomBookingCreatedBooking,
    RoomBookingRoom,
)

router = APIRouter(
    prefix="/meetings",
    tags=["Meetings"],
    route_class=AutoDeriveResponsesAPIRoute,
)


class _RoomBookingTransport:
    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self.api: RoomBookingClient | None = None

    def start(self, accounts: InNoHassleAccounts, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        target = settings.room_booking_integration
        if target is None:
            return
        auth = ServiceToServiceAuth(accounts, target, audience="room-booking")
        self._client = httpx.AsyncClient(auth=auth, transport=transport)
        self.api = RoomBookingClient(self._client, auth.api_url)

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
            self.api = None


room_booking_transport = _RoomBookingTransport()


def _event_view(event: Event, participants: list[ParticipantView]) -> EventView:
    is_archived, archived_at = archive_state(event.archive_after, event.manually_archived_at, dtm.datetime.now(dtm.UTC))
    return EventView(
        **event.model_dump(exclude={"participants", "room_booking_in_progress", "manually_archived_at"}),
        participants=participants,
        is_archived=is_archived,
        archived_at=archived_at,
    )


def _participant_view(
    participant: Participant, *, email: str | None, name: str | None, username: str | None
) -> ParticipantView:
    return ParticipantView(
        user_id=participant.user_id,
        availability=participant.availability,
        email=email,
        name=name,
        telegram=f"@{username.lstrip('@')}" if username else None,
    )


async def _full_event_view(event: Event, accounts: InNoHassleAccounts) -> EventView:
    if not event.participants:
        return _event_view(event, [])
    user_ids = list(dict.fromkeys(p.user_id for p in event.participants))
    try:
        profiles = await accounts.get_users(user_ids)
    except httpx.HTTPError, ValidationError, ValueError:
        logger.warning("Failed to enrich When2Meet participants from Accounts", exc_info=True)
        profiles = {}
    participants = []
    for participant in event.participants:
        profile = profiles.get(participant.user_id)
        info = profile.innopolis_info if profile else None
        telegram = profile.telegram_info if profile else None
        participants.append(
            _participant_view(
                participant,
                email=info.email if info else None,
                name=info.name if info else None,
                username=telegram.username if telegram else None,
            )
        )
    return _event_view(event, participants)


def _own_availability(event: Event, user: UserClaims) -> EventView:
    participants = [
        _participant_view(p, email=user.email, name=user.name, username=user.telegram_username)
        for p in event.participants
        if p.user_id == user.uid
    ]
    view = _event_view(event, participants)
    if view.owner_id != user.uid:
        view.owner_id = None
    if view.booked_room:
        view.booked_room = BookedRoom(room_id=view.booked_room.room_id)
    return view


def _event_summary(event: Event) -> EventSummary:
    is_archived, archived_at = archive_state(
        event.archive_after,
        event.manually_archived_at,
        dtm.datetime.now(dtm.UTC),
    )
    return EventSummary(
        **event.model_dump(
            include={"id", "slug", "name", "description", "created_at", "selected_time", "archive_after"}
        ),
        participants_count=len(event.participants),
        is_archived=is_archived,
        archived_at=archived_at,
    )


def _booking_overlaps(booking: RoomBookingBooking, start: dtm.datetime, end: dtm.datetime) -> bool:
    return booking.start < end and booking.end > start


def _room_view(room: RoomBookingRoom) -> AvailableRoom:
    return AvailableRoom(
        id=room.id,
        name=room.title,
        capacity=room.capacity,
        location=room.short_name,
    )


def _selected_time_for_room_booking(event: Event) -> tuple[dtm.datetime, dtm.datetime]:
    if event.selected_time is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Selected meeting time is not set")
    return event.selected_time.start_datetime, event.selected_time.end_datetime


def room_booking_client() -> RoomBookingClient:
    if settings.room_booking_integration is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Room Booking integration is not configured",
        )
    if room_booking_transport.api is None:
        raise RuntimeError("Room Booking client has not been started")
    return room_booking_transport.api


def _room_booking_error_detail(error: ApiError) -> object:
    try:
        data = json.loads(error.raw_body)
    except ValueError:
        return "Room Booking API returned an error"
    if isinstance(data, dict) and "detail" in data:
        return data["detail"]
    return data


async def _room_booking_call[T](operation: Awaitable[T], *, forward_client_errors: bool = False) -> T:
    try:
        return await operation
    except ApiError as exc:
        if forward_client_errors and exc.status_code in {400, 403, 404}:
            raise HTTPException(
                status_code=exc.status_code,
                detail=_room_booking_error_detail(exc),
            ) from exc
        logger.warning("Room Booking API returned an error", exc_info=True)
        raise HTTPException(status_code=502, detail="Room Booking API returned an error") from exc
    except TransportError as exc:
        logger.warning("Failed to call Room Booking API", exc_info=True)
        raise HTTPException(status_code=502, detail="Failed to call Room Booking API") from exc
    except ResponseValidationError as exc:
        if not 200 <= exc.status_code < 300:
            logger.warning("Room Booking API returned an error", exc_info=True)
            raise HTTPException(status_code=502, detail="Room Booking API returned an error") from exc
        logger.warning("Room Booking API returned an invalid response", exc_info=True)
        raise HTTPException(status_code=502, detail="Room Booking API returned an invalid response") from exc


async def _room_booking_post(body: CreateBookingRequest, actor_user_id: str) -> RoomBookingCreatedBooking:
    booking = await _room_booking_call(
        room_booking_client().room_booking_s2s_create_booking(body=body, actor_user_id=actor_user_id),
        forward_client_errors=True,
    )
    return RoomBookingCreatedBooking.model_validate(booking.model_dump())


async def _room_booking_patch(
    outlook_booking_id: str, body: PatchBookingRequest, actor_user_id: str
) -> RoomBookingCreatedBooking:
    booking = await _room_booking_call(
        room_booking_client().room_booking_s2s_update_booking(
            outlook_booking_id=outlook_booking_id, body=body, actor_user_id=actor_user_id
        ),
        forward_client_errors=True,
    )
    return RoomBookingCreatedBooking.model_validate(booking.model_dump())


async def _room_booking_delete(outlook_booking_id: str, actor_user_id: str) -> None:
    await _room_booking_call(
        room_booking_client().room_booking_s2s_delete_booking(
            outlook_booking_id=outlook_booking_id, actor_user_id=actor_user_id
        ),
        forward_client_errors=True,
    )


async def _get_rooms() -> list[RoomBookingRoom]:
    rooms = await _room_booking_call(room_booking_client().room_booking_s2s_rooms(include_red=True))
    return [RoomBookingRoom.model_validate(room.model_dump()) for room in rooms]


async def _get_room_bookings(room_ids: list[str], start: dtm.datetime, end: dtm.datetime) -> list[RoomBookingBooking]:
    bookings = await _room_booking_call(
        room_booking_client().room_booking_s2s_bookings(room_ids=room_ids, start=start, end=end)
    )
    return [RoomBookingBooking.model_validate(booking.model_dump()) for booking in bookings]


async def _get_room_can_book(
    room_id: str, start: dtm.datetime, end: dtm.datetime, actor_user_id: str
) -> RoomBookingCanBook:
    can_book = await _room_booking_call(
        room_booking_client().room_booking_s2s_can_book(id=room_id, actor_user_id=actor_user_id, start=start, end=end)
    )
    return RoomBookingCanBook.model_validate(can_book.model_dump())


async def _get_available_rooms_for_time(
    start: dtm.datetime,
    end: dtm.datetime,
    actor_user_id: str,
) -> list[AvailableRoom]:
    rooms = await _get_rooms()
    can_book_results = await asyncio.gather(
        *[_get_room_can_book(room.id, start, end, actor_user_id) for room in rooms],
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

    bookings = await _get_room_bookings(
        [room.id for room in bookable_rooms],
        start=start,
        end=end,
    )
    busy_room_ids = {booking.room_id for booking in bookings if _booking_overlaps(booking, start, end)}

    return [_room_view(room) for room in bookable_rooms if room.id not in busy_room_ids]


async def _book_room(
    event: Event,
    room_id: str,
    booking_title: str | None,
    actor_user_id: str,
) -> BookedRoom:
    start, end = _selected_time_for_room_booking(event)

    can_book = await _get_room_can_book(room_id, start, end, actor_user_id)
    if not can_book.can_book:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=can_book.reason_why_cannot or "Room is unavailable for the selected meeting time",
        )

    booking = await _room_booking_post(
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
        actor_user_id=actor_user_id,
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


async def _cancel_room_booking(booked_room: BookedRoom, actor_user_id: str) -> None:
    try:
        await _room_booking_delete(_manageable_booking_id(booked_room), actor_user_id=actor_user_id)
    except HTTPException as exc:
        if exc.status_code != status.HTTP_404_NOT_FOUND:
            raise


async def _update_room_booking(
    event: Event,
    *,
    selected_time: bool,
    booking_title: str | None,
    actor_user_id: str,
) -> BookedRoom:
    if event.booked_room is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Room is not booked for this meeting")
    start, end = _selected_time_for_room_booking(event)

    booking = await _room_booking_patch(
        _manageable_booking_id(event.booked_room),
        PatchBookingRequest(
            title=booking_title,
            start=start if selected_time else None,
            end=end if selected_time else None,
        ),
        actor_user_id=actor_user_id,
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
    update_booking_time: bool,
    actor_user_id: str,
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
                    actor_user_id=actor_user_id,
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
    actor_user_id: str,
) -> Event:
    await _require_room_booking_lock(
        event,
        require_unbooked=True,
        detail="Room booking is already in progress for this meeting",
    )

    try:
        booked_room = await _book_room(event, room_id, booking_title, actor_user_id)
    except Exception:
        await _release_room_booking_lock(event)
        raise

    return await _save_booked_room(event, booked_room)


async def _change_meeting_room(
    event: Event,
    room_id: str,
    booking_title: str | None,
    actor_user_id: str,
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
        new_booked_room = await _book_room(locked_event, room_id, booking_title, actor_user_id)
        await _cancel_room_booking(old_booked_room, actor_user_id)
        return await _replace_booked_room(locked_event, new_booked_room)
    except Exception:
        if new_booked_room is not None:
            try:
                await _cancel_room_booking(new_booked_room, actor_user_id)
            except HTTPException:
                logger.warning("Failed to roll back newly created Room Booking reservation", exc_info=True)
        await _release_room_booking_lock(event)
        raise


async def _update_meeting_room_booking_title(event: Event, booking_title: str, actor_user_id: str) -> Event:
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
                actor_user_id=actor_user_id,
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


async def _cancel_meeting_room(event: Event, actor_user_id: str) -> Event:
    await _require_room_booking_lock(
        event,
        require_unbooked=False,
        detail="Room booking is already being changed for this meeting",
    )

    try:
        locked_event = await _locked_event_with_booked_room(event)
        booked_room = cast(BookedRoom, locked_event.booked_room)
        await _cancel_room_booking(booked_room, actor_user_id)
        return await _replace_booked_room(locked_event, None)
    except Exception:
        await _release_room_booking_lock(event)
        raise


async def _cancel_room_before_delete(event: Event, actor_user_id: str) -> None:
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
            await _cancel_room_booking(locked_event.booked_room, actor_user_id)
            await Event.find_one(
                Event.id == event.id,
                {"room_booking_in_progress": True},
            ).update({"$set": {"booked_room": None}})
    except Exception:
        await _release_room_booking_lock(event)
        raise


async def _get_meeting_or_404(meeting_ref: str) -> Event:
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


@router.get(
    "/",
    responses={
        status.HTTP_200_OK: {"description": "List of meetings owned by the user"},
    },
)
async def get_my_meetings(
    auth: UserOrAiAuthDep,
    meeting_status: Annotated[MeetingStatus, Query(alias="status")] = MeetingStatus.ACTIVE,
) -> list[EventSummary]:
    """Get meetings owned by the authenticated user."""
    events = await events_repo.get_my_events(auth.user.uid, meeting_status, dtm.datetime.now(dtm.UTC))
    return [_event_summary(event) for event in events]


@router.post(
    "/",
    responses={
        status.HTTP_201_CREATED: {"description": "New meeting is created"},
    },
    status_code=status.HTTP_201_CREATED,
)
async def create_meeting(event_in: EventCreate, auth: UserOrAiAuthDep) -> EventView:
    """Create a new meeting with time slots."""
    event = await events_repo.create(event_in, owner_id=auth.user.uid)
    return _event_view(event, [])


@router.get(
    "/participating",
    responses={
        status.HTTP_200_OK: {"description": "List of meetings where the user is a participant"},
    },
)
async def get_participating_meetings(
    auth: UserOrAiAuthDep,
    meeting_status: Annotated[MeetingStatus, Query(alias="status")] = MeetingStatus.ACTIVE,
) -> list[EventSummary]:
    """Get meetings where the authenticated user is a participant."""
    events = await events_repo.get_participating_events(
        auth.user.uid,
        meeting_status,
        dtm.datetime.now(dtm.UTC),
    )
    return [_event_summary(event) for event in events]


@router.get(
    "/{meeting_ref}",
    responses={
        status.HTTP_200_OK: {"description": "Meeting info"},
        status.HTTP_404_NOT_FOUND: {"description": "Meeting not found"},
    },
)
async def get_meeting(meeting_ref: str, auth: UserOrAiAuthDep, accounts: AccountsDep) -> EventView:
    """Get meeting details and participants' availability."""
    event = await _get_meeting_or_404(meeting_ref)
    if auth.caller is not None:
        return _own_availability(event, auth.user)
    return await _full_event_view(event, accounts)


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
    meeting_ref: str, event_update: EventUpdate, auth: INH_TOKEN_AUTH, accounts: AccountsDep
) -> EventView:
    """Update meeting details (owner only)."""
    event = await _get_meeting_or_404(meeting_ref)
    _ensure_owner(event, auth.uid, "update")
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
        event = await _update_meeting_room_booking(
            event,
            event_update,
            update_booking_time=updates_booking_time,
            actor_user_id=auth.uid,
        )
        return await _full_event_view(event, accounts)

    event = await events_repo.update_event(event, event_update)
    return await _full_event_view(event, accounts)


@router.post(
    "/{meeting_ref}/archive",
    responses={
        status.HTTP_200_OK: {"description": "Meeting archived"},
        status.HTTP_403_FORBIDDEN: {"description": "Not an owner"},
        status.HTTP_404_NOT_FOUND: {"description": "Meeting not found"},
    },
)
async def archive_meeting(meeting_ref: str, auth: INH_TOKEN_AUTH, accounts: AccountsDep) -> EventView:
    """Archive a meeting manually (owner only)."""
    event = await _get_meeting_or_404(meeting_ref)
    _ensure_owner(event, auth.uid, "archive")

    now = dtm.datetime.now(dtm.UTC)
    is_archived, _ = archive_state(event.archive_after, event.manually_archived_at, now)
    if not is_archived:
        event = await events_repo.archive_event(event, now)
    return await _full_event_view(event, accounts)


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
async def delete_meeting(meeting_ref: str, auth: INH_TOKEN_AUTH) -> None:
    """Delete a meeting (owner only)."""
    event = await _get_meeting_or_404(meeting_ref)
    _ensure_owner(event, auth.uid, "delete")

    try:
        await _cancel_room_before_delete(event, auth.uid)
        await events_repo.delete_event(event)
    finally:
        await _release_room_booking_lock(event)


@router.put(
    "/{meeting_ref}/participants",
    responses={
        status.HTTP_200_OK: {"description": "Participant availability updated"},
        status.HTTP_404_NOT_FOUND: {"description": "Meeting not found"},
        status.HTTP_409_CONFLICT: {"description": "Meeting is archived"},
    },
)
async def update_participant(
    meeting_ref: str, participant_in: ParticipantUpdate, auth: UserOrAiAuthDep, accounts: AccountsDep
) -> EventView:
    """Add or update a participant's availability for a meeting."""
    event = await _get_meeting_or_404(meeting_ref)
    _ensure_active(event)

    event = await events_repo.update_participant(event, participant_in, user_id=auth.user.uid)
    if auth.caller is not None:
        return _own_availability(event, auth.user)
    return await _full_event_view(event, accounts)


@router.delete(
    "/{meeting_ref}/participants/{user_id}",
    responses={
        status.HTTP_200_OK: {"description": "Participant removed"},
        status.HTTP_403_FORBIDDEN: {"description": "Not allowed to remove this participant"},
        status.HTTP_404_NOT_FOUND: {"description": "Meeting or participant not found"},
        status.HTTP_409_CONFLICT: {"description": "Meeting is archived"},
    },
)
async def delete_participant(meeting_ref: str, user_id: str, auth: INH_TOKEN_AUTH, accounts: AccountsDep) -> EventView:
    """Remove a participant from a meeting (owner or the participant themselves)."""
    event = await _get_meeting_or_404(meeting_ref)
    participant = _get_participant_or_404(event, user_id)
    _ensure_can_delete_participant(event, participant, auth.uid)
    _ensure_active(event)

    event = await events_repo.delete_participant(event, user_id)
    return await _full_event_view(event, accounts)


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
    meeting_ref: str, request_body: BookRoomRequest, auth: INH_TOKEN_AUTH, accounts: AccountsDep
) -> EventView:
    """Book a room for the meeting's selected time window (owner only)."""
    event = await _get_meeting_or_404(meeting_ref)
    _ensure_owner(event, auth.uid, "book a room for")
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
        auth.uid,
    )
    return await _full_event_view(event, accounts)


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
    meeting_ref: str, request_body: BookRoomRequest, auth: INH_TOKEN_AUTH, accounts: AccountsDep
) -> EventView:
    """Change the booked room for a meeting (owner only)."""
    event = await _get_meeting_or_404(meeting_ref)
    _ensure_owner(event, auth.uid, "change the booked room for")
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
                auth.uid,
            )
        return await _full_event_view(event, accounts)

    event = await _change_meeting_room(
        event,
        request_body.room_id,
        request_body.title,
        auth.uid,
    )
    return await _full_event_view(event, accounts)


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
async def cancel_room_for_meeting(meeting_ref: str, auth: INH_TOKEN_AUTH, accounts: AccountsDep) -> EventView:
    """Cancel the booked room for a meeting (owner only)."""
    event = await _get_meeting_or_404(meeting_ref)
    _ensure_owner(event, auth.uid, "cancel the booked room for")
    _ensure_active(event)
    if event.booked_room is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Room is not booked for this meeting")

    event = await _cancel_meeting_room(event, auth.uid)
    return await _full_event_view(event, accounts)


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
    auth: INH_TOKEN_AUTH,
) -> list[AvailableRoom]:
    """Get rooms free and bookable by the verified meeting organizer (owner only)."""
    event = await _get_meeting_or_404(meeting_ref)
    _ensure_owner(event, auth.uid, "select rooms for")
    if event.selected_time is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Selected meeting time is not set")
    start, end = _selected_time_for_room_booking(event)

    return await _get_available_rooms_for_time(
        start=start,
        end=end,
        actor_user_id=auth.uid,
    )
