from typing import Annotated

from fastapi import Depends, HTTPException, status

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserDep, UserJWT
from src.common_sqlalchemy import SessionDep
from src.schedule_assistant.config import settings
from src.schedule_assistant.modules.distributions.repository import DistributionUploadRepository
from src.schedule_assistant.modules.instructor_preferences.repository import PreferenceInviteRepository
from src.schedule_assistant.modules.issues.booking_window import MSK
from src.schedule_assistant.modules.schedule_config.repository import ScheduleConfigRepository
from src.schedule_assistant.modules.terms.repository import TermRepository
from src.schedule_assistant.modules.terms.schemas import TermStatus
from src.schedule_assistant.utcnow import utcnow


def get_term_repository(session: SessionDep) -> TermRepository:
    return TermRepository(session)


TermRepoDep = Annotated[TermRepository, Depends(get_term_repository)]


def get_schedule_config_repository(session: SessionDep, term_id: str) -> ScheduleConfigRepository:
    """Schedule config of the `{term_id}` path term; 404 when the term does not exist. No visibility check."""
    config_repo = ScheduleConfigRepository(session, term_id)
    if config_repo.get_status() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Term not found: {term_id!r}")
    return config_repo


ScheduleConfigRepoDep = Annotated[ScheduleConfigRepository, Depends(get_schedule_config_repository)]


def get_visible_schedule_config_repositories(session: SessionDep, terms: TermRepoDep) -> list[ScheduleConfigRepository]:
    """Configs of every term everyone sees, ordered by start date."""
    return [ScheduleConfigRepository(session, term_id) for term_id in terms.visible_term_ids()]


VisibleScheduleConfigReposDep = Annotated[
    list[ScheduleConfigRepository], Depends(get_visible_schedule_config_repositories)
]


def get_running_schedule_config_repositories(session: SessionDep, terms: TermRepoDep) -> list[ScheduleConfigRepository]:
    """Configs of terms everyone sees that have not ended yet (running or upcoming), ordered by start date."""
    today = utcnow().astimezone(MSK).date()
    return [ScheduleConfigRepository(session, term_id) for term_id in terms.visible_term_ids(running_on=today)]


RunningScheduleConfigReposDep = Annotated[
    list[ScheduleConfigRepository], Depends(get_running_schedule_config_repositories)
]


def get_preference_invite_repository(session: SessionDep) -> PreferenceInviteRepository:
    return PreferenceInviteRepository(session)


PreferenceInviteRepoDep = Annotated[PreferenceInviteRepository, Depends(get_preference_invite_repository)]


User = UserJWT()
AiTools = ServiceJWT("schedule-assistant/ai-tools", act_sub="uid")
S2S = ServiceJWT("schedule-assistant/s2s", act_sub="all")
OwnerBoundS2S = ServiceJWT("schedule-assistant/s2s", act_sub="uid")

S2SDep = Annotated[Auth, Depends(Accept(S2S))]
S2SOrOwnerDep = Annotated[Auth, Depends(Accept(S2S, OwnerBoundS2S))]
UserOrAiDep = Annotated[Auth, Depends(Accept(User, AiTools))]
PublicOrAiDep = Annotated[Auth | None, Depends(Accept(User, AiTools, NoToken()))]


def is_moderator(auth: Auth | None) -> bool:
    return auth is not None and auth.has_role(settings.moderator_emails)


async def verify_moderator_dep(auth: UserDep) -> Auth:
    if not is_moderator(auth):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is not a moderator",
        )
    return auth


ModeratorDep = Annotated[Auth, Depends(verify_moderator_dep)]


def require_visible_term(config_repo: ScheduleConfigRepository, auth: Auth | None) -> None:
    if config_repo.get_status() == TermStatus.HIDDEN and not is_moderator(auth):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Term not found: {config_repo.term_id!r}")


def get_readable_schedule_config_repository(
    config_repo: ScheduleConfigRepoDep, auth: UserDep
) -> ScheduleConfigRepository:
    require_visible_term(config_repo, auth)
    return config_repo


ReadableScheduleConfigRepoDep = Annotated[ScheduleConfigRepository, Depends(get_readable_schedule_config_repository)]


def get_distribution_upload_repository(
    session: SessionDep, config_repo: ReadableScheduleConfigRepoDep
) -> DistributionUploadRepository:
    return DistributionUploadRepository(session, config_repo.term_id)


DistributionUploadRepoDep = Annotated[DistributionUploadRepository, Depends(get_distribution_upload_repository)]
