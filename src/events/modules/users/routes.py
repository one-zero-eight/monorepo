from fastapi import APIRouter
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from starlette.responses import Response

from src.events.calendars import published_calendar
from src.events.clubs_client import ClubsDep
from src.events.dependencies import UserOrAiDep, resolve_user_roles
from src.events.schemas import MeOut

router = APIRouter(
    prefix="/users",
    tags=["Users"],
    route_class=AutoDeriveResponsesAPIRoute,
)


@router.get("/me")
async def get_me(auth: UserOrAiDep, clubs_client: ClubsDep) -> MeOut:
    """Get the current user's roles and owned clubs."""
    roles = await resolve_user_roles(auth, clubs_client)
    role_names: list[str] = []
    if roles.is_club_leader:
        role_names.append("club-leader")
    if roles.is_event_manager:
        role_names.append("event-manager")
    if roles.is_moderator:
        role_names.append("moderator")
    if roles.is_club_moderator:
        role_names.append("club-moderator")
    return MeOut(roles=role_names, clubs=roles.clubs)


@router.get(
    "/me/events.ics",
    response_class=Response,
    responses={200: {"content": {"text/calendar": {"schema": {"type": "string"}}}}},
)
async def get_my_enrolled_events_ics(auth: UserOrAiDep, *, clubs_client: ClubsDep) -> Response:
    """ICS feed of published events the current user is enrolled in."""
    return Response(
        content=await published_calendar(auth.user.email, clubs_client=clubs_client), media_type="text/calendar"
    )
