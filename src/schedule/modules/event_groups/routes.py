"""Public event groups and schedule imports with the schedule/import-schedule scope."""

from typing import Annotated
from urllib.parse import unquote

from fastapi import APIRouter, Body, UploadFile
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from starlette.responses import JSONResponse

from src.schedule.config import settings
from src.schedule.dependencies import CatalogAuthDep, EventGroupRepoDep, UserPublicAuthDep, VerifyParserDep
from src.schedule.exceptions import (
    EventGroupNotFoundException,
    EventGroupWithMissingPath,
    ForbiddenException,
    IncorrectCredentialsException,
)
from src.schedule.modules.event_groups import service
from src.schedule.modules.event_groups.schemas import (
    CreateEventGroup,
    ListEventGroupsResponse,
    UpdateEventGroup,
    ViewEventGroup,
)
from src.schedule.modules.schedule_assistant.client import schedule_assistant_client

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
    event_group_view = await service.create_group(event_groups, event_group)
    return JSONResponse(status_code=201, content=event_group_view.model_dump(mode="json"))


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
    return await service.update_group(event_groups, event_group_id, update_scheme)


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

    await service.delete_group(event_groups, alias)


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

    return ListEventGroupsResponse.from_iterable(await service.group_catalog(event_groups))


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
    result = await service.store_group_calendar(
        event_groups, event_group_id, await ics_file.read(), ics_file.content_type
    )
    return service.calendar_upload_response(result)


# ^^^^^^^^^^^^^ ICS-related ^^^^^^^^^^^^^^^^^^^^^^^^ #
