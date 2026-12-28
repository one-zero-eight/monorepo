"""Browse published events and manage enrollment."""

import datetime as dtm
from typing import Annotated

from beanie import PydanticObjectId
from fastapi import APIRouter, HTTPException, Query
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from starlette.responses import RedirectResponse, Response

from src.clients.clubs import ClientError, ClubsClient
from src.events import repo as events_repo
from src.events.calendars import published_calendar
from src.events.clubs_client import ClubsDep
from src.events.dependencies import (
    ModeratorDep,
    PublicOrAiDep,
    PublicOrS2SDep,
    UserOrAiDep,
    event_viewer,
)
from src.events.images_repo import images_repo
from src.events.mongo import Event, HostType, PublicEvent
from src.events.schemas import EventListItem, EventOut, EventViewer
from src.events.service import can_edit, load_clubs_for_hosts, to_public_hosts, utcnow
from src.events.time_utils import TZAwareDateTime
from src.events.views import build_event_list_item, build_event_out
from src.logging_ import logger

router = APIRouter(
    prefix="/events",
    tags=["Events"],
    route_class=AutoDeriveResponsesAPIRoute,
)

ics_router = APIRouter(
    tags=["Events"],
    route_class=AutoDeriveResponsesAPIRoute,
)


async def _get_published_or_404(id: PydanticObjectId) -> tuple[Event, PublicEvent]:
    event = await events_repo.get(id)
    if event is None or event.public is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return event, event.public


@router.get("/")
async def list_events(
    from_: Annotated[TZAwareDateTime | None, Query(alias="from")] = None,
    to_: Annotated[TZAwareDateTime | None, Query(alias="to")] = None,
    club_id: Annotated[str | None, Query(alias="club")] = None,
    auth: PublicOrAiDep = None,
    *,
    clubs_client: ClubsDep,
) -> list[EventListItem]:
    """List published events; defaults to the current month window."""
    viewer = event_viewer(auth) if auth else None
    now = utcnow()
    from_dt = from_ if from_ is not None else now
    to_dt = to_ if to_ is not None else now + dtm.timedelta(days=30)
    if from_dt > to_dt:
        raise HTTPException(status_code=400, detail="from must not be later than to")
    events = await events_repo.list_published(from_dt, to_dt, club_id)
    published = [(event, event.public) for event in events if event.public is not None]
    all_hosts = [host for _, public in published for host in public.data.hosts]
    clubs = await load_clubs_for_hosts(all_hosts, clubs_client=clubs_client)
    return [
        build_event_list_item(event, public, viewer, to_public_hosts(public.data.hosts, clubs))
        for event, public in published
    ]


@ics_router.get(
    "/events.ics",
    response_class=Response,
    responses={200: {"content": {"text/calendar": {"schema": {"type": "string"}}}}},
)
async def get_events_ics(_: PublicOrS2SDep, *, clubs_client: ClubsDep) -> Response:
    """ICS feed of all published events (no descriptions or enrollment filtering)."""
    return Response(content=await published_calendar(clubs_client=clubs_client), media_type="text/calendar")


async def _published_event_out(
    event: Event, public: PublicEvent, viewer: EventViewer | None, clubs_client: ClubsClient
) -> EventOut:
    hosts = public.data.hosts
    lookup = hosts
    if viewer and viewer.innohassle_id != event.creator_id:
        lookup = [*hosts, *event.draft.data.hosts]
    try:
        clubs = await load_clubs_for_hosts(lookup, clubs_client=clubs_client)
    except ClientError:
        # Enrollment is local. Never grant editing rights or invent a club name during an outage.
        logger.warning("Clubs unavailable for published event %s", event.id)
        clubs = {}
        hosts = [host for host in hosts if host.type == HostType.EXTERNAL]

    return build_event_out(
        event, public, to_public_hosts(hosts, clubs), viewer, can_edit=can_edit(event, viewer, clubs)
    )


@router.get("/{id}")
async def get_event(id: PydanticObjectId, auth: PublicOrAiDep, *, clubs_client: ClubsDep) -> EventOut:
    """Get a published event."""
    event, public = await _get_published_or_404(id)
    return await _published_event_out(event, public, event_viewer(auth) if auth else None, clubs_client)


@router.post("/{id}/enroll")
async def enroll(id: PydanticObjectId, auth: UserOrAiDep, *, clubs_client: ClubsDep) -> EventOut:
    """Enroll the current user in the event (stores email)."""
    event = await events_repo.enroll(id, auth.user.email)
    if event is None or event.public is None:
        await _get_published_or_404(id)
        raise HTTPException(400, "Event is at capacity")
    return await _published_event_out(event, event.public, event_viewer(auth), clubs_client)


@router.post("/{id}/unenroll")
async def unenroll(id: PydanticObjectId, auth: UserOrAiDep, *, clubs_client: ClubsDep) -> EventOut:
    """Unenroll the current user from the event."""
    event = await events_repo.unenroll(id, auth.user.email)
    if event is None or event.public is None:
        raise HTTPException(404, "Event not found")
    return await _published_event_out(event, event.public, event_viewer(auth), clubs_client)


@router.delete("/{id}")
async def unpublish_event(id: PydanticObjectId, _: ModeratorDep) -> None:
    """Unpublish the event by erasing its public data (moderator only)."""
    event, _public = await _get_published_or_404(id)
    await event.set({Event.public: None})


@router.get("/{id}/image")
async def get_event_image(id: PydanticObjectId) -> RedirectResponse:
    """Redirect to the event image in MinIO (public; for <img src>)."""
    _, public = await _get_published_or_404(id)
    image_id = public.data.image_id
    if not image_id:
        raise HTTPException(status_code=404, detail="No image available")
    return RedirectResponse(url=images_repo.get_url(image_id))
