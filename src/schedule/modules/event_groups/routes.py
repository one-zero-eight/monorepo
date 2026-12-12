from typing import Annotated
from urllib.parse import unquote

import aiofiles
import icalendar
from fastapi import APIRouter, Body, HTTPException, UploadFile
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from sqlalchemy.exc import IntegrityError
from starlette.responses import JSONResponse

from src.schedule.config import settings
from src.schedule.dependencies import CatalogAuthDep, EventGroupRepoDep, UserPublicAuthDep, VerifyParserDep
from src.schedule.exceptions import (
    EventGroupNotFoundException,
    EventGroupWithMissingPath,
    ForbiddenException,
    IncorrectCredentialsException,
)
from src.schedule.modules.event_groups.schemas import (
    CreateEventGroup,
    ListEventGroupsResponse,
    UpdateEventGroup,
    ViewEventGroup,
)
from src.schedule.modules.schedule_assistant.client import schedule_assistant_client
from src.schedule.utils import locate_ics_by_path

router = APIRouter(prefix="/event-groups", tags=["Event Groups"], route_class=AutoDeriveResponsesAPIRoute)


@router.post(
    "/",
    responses={
        201: {"description": "Event group created successfully", "model": ViewEventGroup},
        409: {"description": "Integrity error, unique constraint violation. Return existing event group"},
        **IncorrectCredentialsException.responses,
    },
    status_code=201,
)
async def create_event_group(event_group: CreateEventGroup, _: VerifyParserDep, event_groups: EventGroupRepoDep):
    try:
        event_group_view = await event_groups.create(event_group)
        return JSONResponse(status_code=201, content=event_group_view.model_dump(mode="json"))
    except IntegrityError as integrity_error:
        detail = integrity_error.args[0]
        raise HTTPException(status_code=409, detail=detail)


@router.post(
    "/batch-create-or-read",
    responses={
        201: {"description": "List of created or existing event groups", "model": ListEventGroupsResponse},
        **IncorrectCredentialsException.responses,
    },
    status_code=201,
)
async def batch_create_event_groups(
    _: VerifyParserDep,
    event_group_repo: EventGroupRepoDep,
    event_groups: Annotated[list[CreateEventGroup], Body(embed=True)],
) -> ListEventGroupsResponse:
    created_groups = await event_group_repo.batch_create_or_read(event_groups)
    return ListEventGroupsResponse.from_iterable(created_groups)


@router.put(
    "/{event_group_id}",
    responses={
        200: {"description": "Event group updated successfully", "model": ViewEventGroup},
        **EventGroupNotFoundException.responses,
        **ForbiddenException.responses,
        **IncorrectCredentialsException.responses,
    },
)
async def update_event_group(
    event_group_id: int, update_scheme: UpdateEventGroup, _: VerifyParserDep, event_groups: EventGroupRepoDep
) -> ViewEventGroup:
    event_group = await event_groups.read(event_group_id)

    if event_group is None:
        raise EventGroupNotFoundException()

    if update_scheme.alias is not None and update_scheme.alias != event_group.alias:
        raise HTTPException(status_code=409, detail="Event group alias cannot be changed")

    event_group = await event_groups.update(event_group_id, update_scheme)
    return event_group


@router.get(
    "/by-path",
    responses={
        200: {"description": "Event group info", "model": ViewEventGroup},
        **EventGroupNotFoundException.responses,
    },
)
async def find_event_group_by_path(path: str, event_groups: EventGroupRepoDep, _: UserPublicAuthDep) -> ViewEventGroup:
    """
    Get event group info by path
    """

    event_group = await event_groups.read_by_path(path)

    if event_group is None:
        raise EventGroupNotFoundException()
    return event_group


@router.get(
    "/by-alias",
    responses={
        200: {"description": "Event group info", "model": ViewEventGroup},
        **EventGroupNotFoundException.responses,
    },
)
async def find_event_group_by_alias(
    alias: str, event_groups: EventGroupRepoDep, _: UserPublicAuthDep
) -> ViewEventGroup:
    """
    Get event group info by alias
    """

    alias = unquote(alias)

    event_group = await event_groups.read_by_alias(alias)

    if event_group is not None:
        return event_group
    if settings.schedule_assistant_integration is not None:
        virtual_groups = await schedule_assistant_client.get_event_groups()
        virtual_group = next((group for group in virtual_groups if group.alias == alias), None)
        if virtual_group is not None:
            return ViewEventGroup(**virtual_group.model_dump(), virtual=True)
    raise EventGroupNotFoundException()


@router.delete(
    "/by-alias",
    responses={
        200: {"description": "Event group deleted successfully"},
        **EventGroupNotFoundException.responses,
    },
)
async def delete_event_group_by_alias(alias: str, _: VerifyParserDep, event_groups: EventGroupRepoDep) -> None:
    """
    Delete event group by alias
    """

    alias = unquote(alias)
    event_group = await event_groups.read_by_alias(alias)

    if event_group is None:
        raise EventGroupNotFoundException()

    await event_groups.delete_by_alias(alias)


@router.delete(
    "/by-tag-alias",
    responses={200: {"description": "Event groups deleted successfully"}},
)
async def delete_event_group_by_tag_alias(tag_alias: str, _: VerifyParserDep, event_groups: EventGroupRepoDep) -> int:
    """
    Delete event groups by its tag alias
    """

    tag_alias = unquote(tag_alias)
    deleted_count = await event_groups.delete_by_tag_alias(tag_alias)
    return deleted_count


@router.get(
    "/{event_group_id}",
    responses={
        200: {"description": "Event group info", "model": ViewEventGroup},
        **EventGroupNotFoundException.responses,
    },
)
async def get_event_group(event_group_id: int, event_groups: EventGroupRepoDep, _: UserPublicAuthDep) -> ViewEventGroup:
    """
    Get event group info by id
    """

    event_group = await event_groups.read(event_group_id)

    if event_group is None:
        raise EventGroupNotFoundException()

    return event_group


@router.get(
    "/",
    responses={
        200: {"description": "List of event groups", "model": ListEventGroupsResponse},
    },
)
async def list_event_groups(event_groups: EventGroupRepoDep, _: CatalogAuthDep) -> ListEventGroupsResponse:
    """
    Get a list of all event groups
    """

    groups = await event_groups.read_all()
    if settings.schedule_assistant_integration is not None:
        local_aliases = {group.alias for group in groups}
        virtual_groups = await schedule_assistant_client.get_event_groups()
        groups.extend(
            ViewEventGroup(**group.model_dump(), virtual=True)
            for group in virtual_groups
            if group.alias not in local_aliases
        )
    return ListEventGroupsResponse.from_iterable(groups)


# ------------------ ICS-related ------------------- #


@router.put(
    "/{event_group_id}/schedule.ics",
    responses={
        200: {"description": ".ics file is not modified"},
        201: {"description": ".ics file updated successfully"},
        # 304: {"description": ".ics file already exists and content is the same"},
        **EventGroupWithMissingPath.responses,
        **EventGroupNotFoundException.responses,
        **IncorrectCredentialsException.responses,
    },
    status_code=201,
    tags=["ICS"],
)
async def set_event_group_ics(
    event_group_id: int, ics_file: UploadFile, _: VerifyParserDep, event_groups: EventGroupRepoDep
):
    """
    Load .ics file to event group by event group id and save file to predefined path
    """
    if ics_file.content_type != "text/calendar":
        return JSONResponse(
            status_code=400,
            content={"detail": f"File content type is {ics_file.content_type}, but should be 'text/calendar'"},
        )

    event_group_path = await event_groups.get_only_path(event_group_id)

    if event_group_path is None:
        raise EventGroupWithMissingPath()

    try:
        from src.schedule.utils import validate_calendar

        calendar = icalendar.Calendar.from_ical(await ics_file.read())
        validate_calendar(calendar)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"detail": f"File is not valid:\n{e}"})

    content = calendar.to_ical()

    try:
        ics_path = locate_ics_by_path(event_group_path)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    if ics_path.exists():
        async with aiofiles.open(ics_path, "rb") as f:
            old_content = await f.read()
            if old_content == content:
                return JSONResponse(status_code=200, content={"detail": "File already exists and content is the same"})
    # make directory if not exists
    ics_path.parent.mkdir(parents=True, exist_ok=True)
    async with aiofiles.open(ics_path, "wb") as f:
        await f.write(content)

    await event_groups.update_timestamp(event_group_id)

    return JSONResponse(status_code=201, content={"detail": "File uploaded successfully"})


# ^^^^^^^^^^^^^ ICS-related ^^^^^^^^^^^^^^^^^^^^^^^^ #
