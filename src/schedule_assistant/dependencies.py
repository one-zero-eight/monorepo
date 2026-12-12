__all__ = [
    "AiReadableScheduleConfigRepoDep",
    "DistributionUploadRepoDep",
    "ModeratorDep",
    "OptionalUserDep",
    "OwnerScheduleDep",
    "PreferenceInviteRepoDep",
    "PublicScheduleConfigRepoDep",
    "ReadableScheduleConfigRepoDep",
    "RunningScheduleConfigReposDep",
    "S2sAuthDep",
    "ScheduleConfigRepoDep",
    "SessionDep",
    "TermRepoDep",
    "UserDep",
    "UserOrAiDep",
    "VisibleScheduleConfigReposDep",
    "get_distribution_upload_repository",
    "get_preference_invite_repository",
    "get_schedule_config_repository",
    "get_session",
    "is_moderator_email",
    "verify_moderator_dep",
]

from collections.abc import Generator
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session, sessionmaker

from src.auth import Accept, Auth, NoToken, ServiceClaims, ServiceJWT, UserClaims, UserJWT
from src.dependencies import INH_TOKEN_AUTH, OPTIONAL_INH_TOKEN_AUTH
from src.schedule_assistant.config import settings
from src.schedule_assistant.modules.distributions.repository import DistributionUploadRepository
from src.schedule_assistant.modules.instructor_preferences.repository import PreferenceInviteRepository
from src.schedule_assistant.modules.issues.booking_window import MSK
from src.schedule_assistant.modules.schedule_config.repository import ScheduleConfigRepository
from src.schedule_assistant.modules.terms.repository import TermRepository
from src.schedule_assistant.modules.terms.schemas import TermStatus
from src.schedule_assistant.utcnow import utcnow


def get_session(request: Request) -> Generator[Session]:
    """Request-scoped session. Commit on success, rollback on error."""
    factory: sessionmaker[Session] = request.app.state.sessionmaker
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


SessionDep = Annotated[Session, Depends(get_session)]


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
DevS2S = ServiceJWT("schedule-assistant/s2s", act_sub="uid")

S2sAuthDep = Annotated[Auth, Depends(Accept(S2S))]
BoundS2sAuthDep = Annotated[Auth, Depends(Accept(S2S, DevS2S))]
UserOrAiDep = Annotated[Auth, Depends(Accept(User, AiTools))]
PublicTimetableAuthDep = Annotated[Auth | None, Depends(Accept(User, AiTools, NoToken()))]


def require_schedule_owner(email: str, auth: BoundS2sAuthDep) -> Auth:
    if (
        isinstance(auth.claims, ServiceClaims)
        and auth.claims.act_sub != "all"
        and auth.user.email.casefold() != email.casefold()
    ):
        raise HTTPException(403, "This key can read only its owner’s schedule")
    return auth


OwnerScheduleDep = Annotated[Auth, Depends(require_schedule_owner)]
UserDep = INH_TOKEN_AUTH


def is_moderator_email(email: str) -> bool:
    normalized = email.casefold()
    return any(moderator_email.casefold() == normalized for moderator_email in settings.moderator_emails)


async def verify_moderator_dep(
    user: UserDep,
) -> UserClaims:
    if not is_moderator_email(user.email):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is not a moderator",
        )
    return user


ModeratorDep = Annotated[UserClaims, Depends(verify_moderator_dep)]


OptionalUserDep = OPTIONAL_INH_TOKEN_AUTH


def readable_config(
    config_repo: ScheduleConfigRepository, user: UserClaims | None, *, moderator_preview: bool = True
) -> ScheduleConfigRepository:
    """Shared term visibility check. AI cannot preview a hidden term through an administrator."""
    if config_repo.get_status() == TermStatus.HIDDEN and (
        user is None or not moderator_preview or not is_moderator_email(user.email)
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Term not found: {config_repo.term_id!r}")
    return config_repo


def get_public_schedule_config_repository(
    config_repo: ScheduleConfigRepoDep, auth: PublicTimetableAuthDep
) -> ScheduleConfigRepository:
    return readable_config(
        config_repo,
        auth.user if auth else None,
        moderator_preview=auth is None or not auth.has_scope("schedule-assistant/ai-tools"),
    )


PublicScheduleConfigRepoDep = Annotated[ScheduleConfigRepository, Depends(get_public_schedule_config_repository)]


def get_readable_schedule_config_repository(
    config_repo: ScheduleConfigRepoDep, user: UserDep
) -> ScheduleConfigRepository:
    """User-only reads retain moderator previews and existing per-term permissions."""
    return readable_config(config_repo, user)


ReadableScheduleConfigRepoDep = Annotated[ScheduleConfigRepository, Depends(get_readable_schedule_config_repository)]


def get_ai_readable_schedule_config_repository(
    config_repo: ScheduleConfigRepoDep, auth: UserOrAiDep
) -> ScheduleConfigRepository:
    return readable_config(config_repo, auth.user, moderator_preview=not auth.has_scope("schedule-assistant/ai-tools"))


AiReadableScheduleConfigRepoDep = Annotated[
    ScheduleConfigRepository, Depends(get_ai_readable_schedule_config_repository)
]


def get_distribution_upload_repository(
    session: SessionDep, config_repo: ReadableScheduleConfigRepoDep
) -> DistributionUploadRepository:
    return DistributionUploadRepository(session, config_repo.term_id)


DistributionUploadRepoDep = Annotated[DistributionUploadRepository, Depends(get_distribution_upload_repository)]
