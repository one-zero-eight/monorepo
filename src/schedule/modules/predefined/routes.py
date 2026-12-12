from fastapi import APIRouter
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute

from src.schedule.dependencies import EventGroupRepoDep, VerifyParserOrAdminDep
from src.schedule.exceptions import ForbiddenException, IncorrectCredentialsException
from src.schedule.modules.predefined.repository import predefined_repository
from src.schedule.modules.predefined.service import update_predefined
from src.schedule.modules.predefined.storage import JsonPredefinedUsers

router = APIRouter(prefix="", tags=["Predefined"], route_class=AutoDeriveResponsesAPIRoute)


@router.get(
    "/get-predefined-data",
    responses={
        200: {"description": "Predefined data"},
        **IncorrectCredentialsException.responses,
        **ForbiddenException.responses,
    },
)
async def get_predefined_data(_: VerifyParserOrAdminDep) -> JsonPredefinedUsers:
    return predefined_repository.storage


@router.post(
    "/update-predefined-data",
    responses={
        200: {
            "description": "Predefined data updated successfully",
        },
        **IncorrectCredentialsException.responses,
        **ForbiddenException.responses,
    },
)
async def update_predefined_data(
    _: VerifyParserOrAdminDep,
    user_storage: JsonPredefinedUsers,
    event_group_repo: EventGroupRepoDep,
) -> list[str]:
    return await update_predefined(user_storage, event_group_repo)
