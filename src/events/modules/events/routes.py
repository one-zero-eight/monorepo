"""Browse published events and manage enrollment."""

import datetime as dtm
from typing import Annotated

from beanie import PydanticObjectId
from fastapi import APIRouter, HTTPException, Query
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from starlette.responses import RedirectResponse, Response

from src.auth import PublicDep
from src.events import repo as events_repo
from src.events.calendars import published_calendar
from src.events.clubs_client import ClubsDep
from src.events.dependencies import (
    ModeratorDep,
    PublicOrAiDep,
    PublicOrS2SDep,
    UserOrAiDep,
    event_viewer,
    resolve_user_roles,
)
from src.events.images_repo import images_repo
from src.events.mongo import EnrollmentType, Event, PublicEvent
from src.events.schemas import EventListItem, EventOut
from src.events.service import load_clubs_for_hosts, resolve_public_hosts, to_public_hosts, utcnow
from src.events.time_utils import TZAwareDateTime
from src.events.views import build_event_list_item, build_event_out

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
    viewer = event_viewer(auth)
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


@router.get("/{id}")
async def get_event(id: PydanticObjectId, auth: PublicOrAiDep, *, clubs_client: ClubsDep) -> EventOut:
    """Get a published event."""
    roles = await resolve_user_roles(auth, clubs_client) if auth else None
    event, public = await _get_published_or_404(id)
    hosts = await resolve_public_hosts(public.data.hosts, clubs_client=clubs_client)
    return build_event_out(event, public, hosts, roles)


@router.post("/{id}/enroll")
async def enroll(id: PydanticObjectId, auth: UserOrAiDep, *, clubs_client: ClubsDep) -> EventOut:
    """Enroll the current user in the event (stores email)."""
    roles = await resolve_user_roles(auth, clubs_client)
    event, public = await _get_published_or_404(id)
    enrollment = public.data.enrollment
    if (
        enrollment.type == EnrollmentType.INTERNAL
        and enrollment.capacity is not None
        and roles.email not in public.enrolled_emails
        and len(public.enrolled_emails) >= enrollment.capacity
    ):
        raise HTTPException(status_code=400, detail="Event is at capacity")
    if roles.email not in public.enrolled_emails:
        public.enrolled_emails.append(roles.email)
        await event.save()
    hosts = await resolve_public_hosts(public.data.hosts, clubs_client=clubs_client)
    return build_event_out(event, public, hosts, roles)


@router.post("/{id}/unenroll")
async def unenroll(id: PydanticObjectId, auth: UserOrAiDep, *, clubs_client: ClubsDep) -> EventOut:
    """Unenroll the current user from the event."""
    roles = await resolve_user_roles(auth, clubs_client)
    event, public = await _get_published_or_404(id)
    if roles.email in public.enrolled_emails:
        public.enrolled_emails.remove(roles.email)
        await event.save()
    hosts = await resolve_public_hosts(public.data.hosts, clubs_client=clubs_client)
    return build_event_out(event, public, hosts, roles)


@router.delete("/{id}")
async def unpublish_event(id: PydanticObjectId, _: ModeratorDep) -> None:
    """Unpublish the event by erasing its public data (moderator only)."""
    event, _public = await _get_published_or_404(id)
    event.public = None
    await event.save()


@router.get("/{id}/image")
async def get_event_image(id: PydanticObjectId, _: PublicDep) -> RedirectResponse:
    """Redirect to the event image in MinIO (public; for <img src>)."""
    _, public = await _get_published_or_404(id)
    image_id = public.data.image_id
    if not image_id:
        raise HTTPException(status_code=404, detail="No image available")
    return RedirectResponse(url=images_repo.get_url(image_id))
