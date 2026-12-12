from fastapi import APIRouter

from src.auth import UserDep
from src.schedule_assistant.dependencies import AiReadableScheduleConfigRepoDep, UserOrAiDep, is_moderator_email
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
async def get_my_student_groups(auth: UserOrAiDep, config_repo: AiReadableScheduleConfigRepoDep) -> list[str]:
    """Return only group codes belonging to the verified actor in a visible term, never membership lists."""
    user = auth.user
    return [group.code for group in schedule_service.get_my_groups(config_repo, user.email)]


@router.get("/me")
async def get_me(auth: UserDep) -> MeResponse:
    return MeResponse(
        email=auth.user.email,
        is_moderator=is_moderator_email(auth.user.email),
    )
