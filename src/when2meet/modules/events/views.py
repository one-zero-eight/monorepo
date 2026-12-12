"""Build meeting summaries, participant details and available room views."""

import datetime as dtm

import httpx

from src.inh_accounts_sdk import InNoHassleAccounts
from src.logging_ import logger
from src.when2meet.mongo import Event, Participant

from .archive import archive_state
from .schemas import AvailableRoom, EventSummary, EventView, ParticipantView, RoomBookingRoom


def event_view(event: Event, participants: list[ParticipantView]) -> EventView:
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


async def full_event_view(event: Event, accounts: InNoHassleAccounts) -> EventView:
    if not event.participants:
        return event_view(event, [])
    user_ids = list(dict.fromkeys(p.user_id for p in event.participants))
    try:
        profiles = await accounts.get_users(user_ids)
    except httpx.HTTPError, ValueError:
        # Availability is useful even when Accounts cannot supply participant profiles.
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
    return event_view(event, participants)


def event_summary(event: Event) -> EventSummary:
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


def room_view(room: RoomBookingRoom) -> AvailableRoom:
    return AvailableRoom(
        id=room.id,
        name=room.title,
        capacity=room.capacity,
        location=room.short_name,
    )
