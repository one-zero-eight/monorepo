from fastapi import APIRouter

from src.auth import UserDep
from src.schedule_assistant.dependencies import ScheduleConfigRepoDep, UserOrAiDep, is_moderator, require_visible_term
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
async def get_my_student_groups(auth: UserOrAiDep, config_repo: ScheduleConfigRepoDep) -> list[str]:
    """List the student’s groups in this term."""
    require_visible_term(config_repo, auth)
    return [group.code for group in schedule_service.get_my_groups(config_repo, auth.user.email)]


@router.get("/me")
async def get_me(auth: UserDep) -> MeResponse:
    return MeResponse(
        email=auth.user.email,
        is_moderator=is_moderator(auth),
    )
