"""Calendars of published events, optionally limited to one participant."""

from typing import Any

from fastapi import APIRouter
from pydantic import EmailStr
from starlette.responses import Response

from src.events.calendars import published_calendar
from src.events.clubs_client import ClubsDep
from src.events.dependencies import S2SDep

router = APIRouter(prefix="/s2s", tags=["Events S2S"])
CALENDAR_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"content": {"text/calendar": {"schema": {"type": "string"}}}}
}


@router.get("/events.ics", response_class=Response, responses=CALENDAR_RESPONSES)
async def get_events_ics(_: S2SDep, *, clubs_client: ClubsDep) -> Response:
    return Response(content=await published_calendar(clubs_client=clubs_client), media_type="text/calendar")


@router.get("/users/{email}/events.ics", response_class=Response, responses=CALENDAR_RESPONSES)
async def get_user_events_ics(email: EmailStr, _: S2SDep, *, clubs_client: ClubsDep) -> Response:
    return Response(content=await published_calendar(email, clubs_client=clubs_client), media_type="text/calendar")
