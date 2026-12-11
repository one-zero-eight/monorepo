from fastapi import APIRouter

from src.schedule_assistant.dependencies import ReadableScheduleConfigRepoDep, VerifyTokenDep, is_moderator_email
from src.schedule_assistant.modules.schedule import service as schedule_service
from src.schedule_assistant.schema_base import ScheduleAssistantSchema

router = APIRouter(tags=["Users"])
term_router = APIRouter(prefix="/terms/{term_id}/me", tags=["Users"])


class MeResponse(ScheduleAssistantSchema):
    email: str
    "Innopolis email of the authenticated user"
    is_moderator: bool
    "Whether the user may modify schedule-assistant data"


@term_router.get("/student-groups")
async def get_my_student_groups(
    user_and_token: VerifyTokenDep, config_repo: ReadableScheduleConfigRepoDep
) -> list[str]:
    """Return only group codes belonging to the verified user, never membership lists."""
    user, _token = user_and_token
    return [group.code for group in schedule_service.get_my_groups(config_repo, user.email)]


@router.get("/me")
async def get_me(user_and_token: VerifyTokenDep) -> MeResponse:
    user, _token = user_and_token
    return MeResponse(
        email=user.email,
        is_moderator=is_moderator_email(user.email),
    )
