"""Group catalog and ingestion business operations for the preserved parser/user API."""

from enum import StrEnum
from urllib.parse import unquote

import aiofiles
import icalendar
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from starlette.responses import JSONResponse

from src.schedule.config import settings
from src.schedule.exceptions import EventGroupNotFoundException, EventGroupWithMissingPath
from src.schedule.modules.event_groups.repository import SqlEventGroupRepository
from src.schedule.modules.event_groups.schemas import CreateEventGroup, UpdateEventGroup, ViewEventGroup
from src.schedule.modules.schedule_assistant.client import schedule_assistant_client
from src.schedule.utils import locate_ics_by_path, validate_calendar


class CalendarUploadResult(StrEnum):
    UPDATED = "updated"
    UNCHANGED = "unchanged"


def calendar_upload_response(result: CalendarUploadResult) -> JSONResponse:
    if result == CalendarUploadResult.UNCHANGED:
        return JSONResponse(status_code=200, content={"detail": "File already exists and content is the same"})
    return JSONResponse(status_code=201, content={"detail": "File uploaded successfully"})


async def create_group(groups: SqlEventGroupRepository, group: CreateEventGroup) -> ViewEventGroup:
    try:
        return await groups.create(group)
    except IntegrityError as error:
        raise HTTPException(409, error.args[0]) from error


async def update_group(groups: SqlEventGroupRepository, group_id: int, update: UpdateEventGroup) -> ViewEventGroup:
    group = await groups.read(group_id)
    if group is None:
        raise EventGroupNotFoundException()
    if update.alias is not None and update.alias != group.alias:
        raise HTTPException(409, "Event group alias cannot be changed")
    return await groups.update(group_id, update)


async def delete_group(groups: SqlEventGroupRepository, alias: str) -> None:
    alias = unquote(alias)
    if await groups.read_by_alias(alias) is None:
        raise EventGroupNotFoundException()
    await groups.delete_by_alias(alias)


async def group_catalog(groups: SqlEventGroupRepository) -> list[ViewEventGroup]:
    catalog = await groups.read_all()
    if settings.schedule_assistant_integration is not None:
        local_aliases = {group.alias for group in catalog}
        catalog.extend(
            ViewEventGroup(**group.model_dump(), virtual=True)
            for group in await schedule_assistant_client.get_event_groups()
            if group.alias not in local_aliases
        )
    return catalog


async def store_group_calendar(
    groups: SqlEventGroupRepository, group_id: int, content: bytes, content_type: str | None
) -> CalendarUploadResult:
    if content_type != "text/calendar":
        raise HTTPException(400, f"File content type is {content_type}, but should be 'text/calendar'")
    path = await groups.get_only_path(group_id)
    if path is None:
        raise EventGroupWithMissingPath()
    try:
        calendar = icalendar.Calendar.from_ical(content)
        validate_calendar(calendar)
    except ValueError as error:
        raise HTTPException(400, f"File is not valid:\n{error}") from error
    canonical = calendar.to_ical()
    try:
        ics_path = locate_ics_by_path(path)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if ics_path.exists():
        async with aiofiles.open(ics_path, "rb") as file:
            if await file.read() == canonical:
                return CalendarUploadResult.UNCHANGED
    ics_path.parent.mkdir(parents=True, exist_ok=True)
    async with aiofiles.open(ics_path, "wb") as file:
        await file.write(canonical)
    await groups.update_timestamp(group_id)
    return CalendarUploadResult.UPDATED
