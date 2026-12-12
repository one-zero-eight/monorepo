"""Calendars of published events, optionally limited to one participant."""

from typing import Any

from fastapi import APIRouter
from pydantic import EmailStr
from starlette.responses import Response

from src.events.calendars import published_calendar
from src.events.dependencies import EventsS2SDep

router = APIRouter(prefix="/s2s", tags=["Events S2S"])
CALENDAR_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"content": {"text/calendar": {"schema": {"type": "string"}}}}
}


@router.get("/events.ics", response_class=Response, responses=CALENDAR_RESPONSES)
async def get_events_ics(_: EventsS2SDep) -> Response:
    return Response(content=await published_calendar(), media_type="text/calendar")


@router.get("/users/{email}/events.ics", response_class=Response, responses=CALENDAR_RESPONSES)
async def get_user_events_ics(email: EmailStr, auth: EventsS2SDep) -> Response:
    auth.audit_target("events.enrolled-feed", {"email": email})
    return Response(content=await published_calendar(email), media_type="text/calendar")
