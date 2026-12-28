import datetime as dtm
from collections.abc import Iterable
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response as FastAPIResponse

from src.schedule_assistant.dependencies import (
    ReadableScheduleConfigRepoDep,
    RunningScheduleConfigReposDep,
    ServiceEmailAccessDep,
    ServiceTokenDep,
    VerifyTokenDep,
    VisibleScheduleConfigReposDep,
)
from src.schedule_assistant.modules.schedule import service
from src.schedule_assistant.modules.schedule.placement import placement_status
from src.schedule_assistant.modules.schedule.schemas import (
    BatchAliasesIcsRequest,
    ComponentPlacement,
    ListVirtualEventGroupsResponse,
    PredefinedAliasesResponse,
    UserGroup,
    UserGroupsResponse,
)
from src.schedule_assistant.modules.schedule_config.schemas import CoursesConfig, StudentsGroups, TermConfig

router = APIRouter(prefix="/terms/{term_id}/schedule", tags=["Schedule"])
integration_router = APIRouter(prefix="/integration", tags=["Schedule Integration"])

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ICS_MEDIA_TYPE = "text/calendar; charset=utf-8"


def _user_email(user_and_token: VerifyTokenDep) -> str:
    user, _token = user_and_token
    return user.email


@router.get("/placement-status")
def get_placement_status(
    config_repo: ReadableScheduleConfigRepoDep,
    start_date: Annotated[dtm.date | None, Query()] = None,
    end_date: Annotated[dtm.date | None, Query()] = None,
) -> dict[str, list[ComponentPlacement]]:
    """Progress by course name and component index, optionally within an inclusive teaching window."""
    selected = None
    if start_date or end_date:
        if not start_date or not end_date or start_date > end_date:
            raise HTTPException(422, "Provide both dates with start_date <= end_date")
        selected = TermConfig.DateRange(start_date=start_date, end_date=end_date)
    term = config_repo.get_term()
    if term is None:
        raise HTTPException(404, "Term not found")
    return placement_status(config_repo.get_courses(), config_repo.get_sections(), term, selected)


@router.get("/my-groups")
async def get_my_groups(
    user_and_token: VerifyTokenDep, config_repo: ReadableScheduleConfigRepoDep
) -> list[StudentsGroups]:
    return service.get_my_groups(config_repo, _user_email(user_and_token))


@integration_router.get("/event-groups")
async def list_event_groups(
    _: ServiceTokenDep, config_repos: VisibleScheduleConfigReposDep
) -> ListVirtualEventGroupsResponse:
    """Event groups of every visible term (preliminary or published), one per alias."""
    return ListVirtualEventGroupsResponse(event_groups=service.list_virtual_event_groups(config_repos))


@integration_router.get("/users/{email}/predefined")
async def get_predefined_aliases(
    email: str, _: ServiceEmailAccessDep, config_repos: RunningScheduleConfigReposDep
) -> PredefinedAliasesResponse:
    """Aliases of `email` in visible terms that have not ended yet (running or upcoming)."""
    return PredefinedAliasesResponse(event_groups=service.get_predefined_aliases(config_repos, email))


@integration_router.get("/users/{email}/groups")
async def get_user_groups(
    email: str, _: ServiceEmailAccessDep, config_repos: RunningScheduleConfigReposDep
) -> UserGroupsResponse:
    """
    Groups of `email` (case-insensitive) in visible terms that have not ended yet, sorted by code: student groups of
    every section whose membership list contains it, and groups the instructor with this email teaches. Membership
    lists are never returned.
    """
    return UserGroupsResponse(
        student_groups=_user_groups(service.get_my_groups(config_repo, email) for config_repo in config_repos),
        taught_groups=_user_groups(service.get_taught_groups(config_repo, email) for config_repo in config_repos),
    )


def _user_groups(groups_by_term: Iterable[list[StudentsGroups]]) -> list[UserGroup]:
    """One group per code; the latest term names it."""
    by_code = {group.code: UserGroup(code=group.code, name=group.name) for groups in groups_by_term for group in groups}
    return [by_code[code] for code in sorted(by_code)]


@integration_router.post(
    "/event-groups/schedule.ics",
    response_class=FastAPIResponse,
    responses={200: {"content": {"text/calendar": {"schema": {"type": "string"}}}}},
)
async def get_event_groups_ics(
    request: BatchAliasesIcsRequest,
    _: ServiceTokenDep,
    config_repos: VisibleScheduleConfigReposDep,
) -> FastAPIResponse:
    """Meetings of the requested aliases from every visible term."""
    return FastAPIResponse(content=service.get_aliases_ics(config_repos, request.aliases), media_type=ICS_MEDIA_TYPE)


@integration_router.get(
    "/event-groups/{alias}/schedule.ics",
    response_class=FastAPIResponse,
    responses={200: {"content": {"text/calendar": {"schema": {"type": "string"}}}}},
)
async def get_event_group_ics(
    alias: str, _: ServiceTokenDep, config_repos: VisibleScheduleConfigReposDep
) -> FastAPIResponse:
    """Meetings of the alias from every visible term."""
    return FastAPIResponse(content=service.get_group_ics(config_repos, alias), media_type=ICS_MEDIA_TYPE)


@router.get("/groups/{group_code}")
async def get_group_schedule(group_code: str, config_repo: ReadableScheduleConfigRepoDep) -> CoursesConfig:
    return service.get_group_schedule(config_repo, group_code)


@router.get("/instructors/{instructor_id}")
async def get_instructor_schedule(instructor_id: str, config_repo: ReadableScheduleConfigRepoDep) -> CoursesConfig:
    return service.get_instructor_schedule(config_repo, instructor_id)


@router.get("/export.xlsx")
async def export_schedule_xlsx(config_repo: ReadableScheduleConfigRepoDep) -> FastAPIResponse:
    file_bytes, filename = service.export_schedule_xlsx(config_repo)
    ascii_name = filename.encode("ascii", "ignore").decode("ascii") or "schedule.xlsx"
    quoted = quote(filename)
    return FastAPIResponse(
        content=file_bytes,
        media_type=XLSX_MEDIA_TYPE,
        headers={
            "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quoted}",
        },
    )
