__all__ = [
    "DistributionUploadRepoDep",
    "ModeratorDep",
    "OptionalUserDep",
    "PreferenceInviteRepoDep",
    "PublicScheduleConfigRepoDep",
    "ReadableScheduleConfigRepoDep",
    "RunningScheduleConfigReposDep",
    "ScheduleConfigRepoDep",
    "ServiceTokenDep",
    "SessionDep",
    "TermRepoDep",
    "VerifyTokenDep",
    "VisibleScheduleConfigReposDep",
    "get_distribution_upload_repository",
    "get_preference_invite_repository",
    "get_schedule_config_repository",
    "get_session",
    "is_moderator_email",
    "verify_moderator_dep",
    "verify_service_email_access",
    "verify_service_token",
    "verify_token_dep",
]

from collections.abc import Generator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session, sessionmaker

from src.dependencies import service_token_scopes
from src.inh_accounts_sdk import UserTokenData, inh_accounts
from src.schedule_assistant.config import settings
from src.schedule_assistant.modules.distributions.repository import DistributionUploadRepository
from src.schedule_assistant.modules.instructor_preferences.repository import PreferenceInviteRepository
from src.schedule_assistant.modules.issues.booking_window import MSK
from src.schedule_assistant.modules.schedule_config.repository import ScheduleConfigRepository
from src.schedule_assistant.modules.terms.repository import TermRepository
from src.schedule_assistant.modules.terms.schemas import TermStatus
from src.schedule_assistant.utcnow import utcnow

bearer_scheme = HTTPBearer(
    scheme_name="Bearer",
    description="Token from [InNoHassle Accounts](https://innohassle.ru/account/token)",
    bearerFormat="JWT",
    auto_error=False,
)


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


SERVICE_SCOPE = "users"
"Scope of the InNoHassle Accounts service JWT (`accounts.api_jwt_token`) shared by monorepo services."
USER_BOUND_SCOPE_PREFIX = f"{SERVICE_SCOPE}:"
"Prefix of per-user `users:<innohassle_id>` scopes issued by `generate-service-token?only_for_me=true`."


@dataclass(frozen=True)
class ServiceCaller:
    innohassle_id: str | None
    "Owner of a per-user `users:<id>` token; None for a service token with the full `users` scope"


async def verify_service_token(
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> ServiceCaller:
    """
    Require an InNoHassle Accounts service JWT with the `users` scope or a per-user `users:<id>` scope.

    `users` is issued by admins via `/tokens/generate-service-token?scopes=users&only_for_me=false`. Any user can issue
    `users:<id>` for themselves, so endpoints about a person accept it only for its owner
    (`ServiceEmailAccessDep`).
    """
    if bearer is None or not bearer.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No credentials provided",
            headers={"WWW-Authenticate": "Bearer"},
        )
    scopes = service_token_scopes(bearer.credentials) or []
    if SERVICE_SCOPE in scopes:
        return ServiceCaller(innohassle_id=None)
    owner_id = next(
        (scope.removeprefix(USER_BOUND_SCOPE_PREFIX) for scope in scopes if scope.startswith(USER_BOUND_SCOPE_PREFIX)),
        None,
    )
    if owner_id:
        return ServiceCaller(innohassle_id=owner_id)
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid service token",
        headers={"WWW-Authenticate": "Bearer"},
    )


ServiceTokenDep = Annotated[ServiceCaller, Depends(verify_service_token)]


async def verify_service_email_access(email: str, caller: ServiceTokenDep) -> None:
    """Allow a per-user `users:<id>` token to read only data about its owner's own Innopolis email."""
    if caller.innohassle_id is None:
        return
    owner = await inh_accounts.get_user(innohassle_id=caller.innohassle_id)
    if owner is None or owner.innopolis_info.email.strip().casefold() != email.strip().casefold():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Per-user service token may access only its owner's data",
        )


ServiceEmailAccessDep = Annotated[None, Depends(verify_service_email_access)]


async def verify_token_dep(
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> tuple[UserTokenData, str]:
    if bearer is None or not bearer.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No credentials provided",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = bearer.credentials
    token_data = inh_accounts.decode_user_token(token)
    if token_data is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return token_data, token


VerifyTokenDep = Annotated[tuple[UserTokenData, str], Depends(verify_token_dep)]


def is_moderator_email(email: str) -> bool:
    normalized = email.casefold()
    return any(moderator_email.casefold() == normalized for moderator_email in settings.moderator_emails)


async def verify_moderator_dep(
    user_and_token: VerifyTokenDep,
) -> tuple[UserTokenData, str]:
    user, token = user_and_token
    if not is_moderator_email(user.email):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is not a moderator",
        )
    return user, token


ModeratorDep = Annotated[tuple[UserTokenData, str], Depends(verify_moderator_dep)]


async def get_optional_user(
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> UserTokenData | None:
    """The user of a valid token, or None without credentials; an invalid token is still rejected."""
    if bearer is None or not bearer.credentials:
        return None
    user, _token = await verify_token_dep(bearer)
    return user


OptionalUserDep = Annotated[UserTokenData | None, Depends(get_optional_user)]


def get_public_schedule_config_repository(
    config_repo: ScheduleConfigRepoDep, user: OptionalUserDep
) -> ScheduleConfigRepository:
    """Schedule config for anonymous readers: hidden terms answer 404 except to moderators, who preview them."""
    if config_repo.get_status() == TermStatus.HIDDEN and (user is None or not is_moderator_email(user.email)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Term not found: {config_repo.term_id!r}")
    return config_repo


PublicScheduleConfigRepoDep = Annotated[ScheduleConfigRepository, Depends(get_public_schedule_config_repository)]


def get_readable_schedule_config_repository(
    config_repo: ScheduleConfigRepoDep, user_and_token: VerifyTokenDep
) -> ScheduleConfigRepository:
    """Schedule config of a term the user may read: moderators read every term, others only visible ones."""
    user, _token = user_and_token
    if config_repo.get_status() == TermStatus.HIDDEN and not is_moderator_email(user.email):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Term not found: {config_repo.term_id!r}")
    return config_repo


ReadableScheduleConfigRepoDep = Annotated[ScheduleConfigRepository, Depends(get_readable_schedule_config_repository)]


def get_distribution_upload_repository(
    session: SessionDep, config_repo: ReadableScheduleConfigRepoDep
) -> DistributionUploadRepository:
    return DistributionUploadRepository(session, config_repo.term_id)


DistributionUploadRepoDep = Annotated[DistributionUploadRepository, Depends(get_distribution_upload_repository)]
