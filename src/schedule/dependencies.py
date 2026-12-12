from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserJWT
from src.schedule.exceptions import ForbiddenException, IncorrectCredentialsException
from src.schedule.modules.event_groups.repository import SqlEventGroupRepository
from src.schedule.modules.schedule_assistant.client import ScheduleAssistantClient
from src.schedule.modules.tags.repository import SqlTagRepository
from src.schedule.modules.users.repository import SqlUserRepository
from src.schedule.storage import SQLAlchemyStorage


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Request-scoped session. Commit on success, rollback on error."""
    storage: SQLAlchemyStorage = request.app.state.sql_storage
    async with storage.sessionmaker() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def get_schedule_assistant(request: Request) -> ScheduleAssistantClient | None:
    return request.app.state.schedule_assistant


ScheduleAssistantDep = Annotated[ScheduleAssistantClient | None, Depends(get_schedule_assistant)]


def get_user_repository(session: SessionDep) -> SqlUserRepository:
    return SqlUserRepository(session)


def get_tag_repository(session: SessionDep) -> SqlTagRepository:
    return SqlTagRepository(session)


def get_event_group_repository(session: SessionDep) -> SqlEventGroupRepository:
    return SqlEventGroupRepository(session)


UserRepoDep = Annotated[SqlUserRepository, Depends(get_user_repository)]
TagRepoDep = Annotated[SqlTagRepository, Depends(get_tag_repository)]
EventGroupRepoDep = Annotated[SqlEventGroupRepository, Depends(get_event_group_repository)]


User = UserJWT()
AiTools = ServiceJWT("schedule/ai-tools", act_sub="uid")
Parser = ServiceJWT("schedule/import-schedule", act_sub="all")

UserDep = Annotated[Auth, Depends(Accept(User))]
UserOrAiDep = Annotated[Auth, Depends(Accept(User, AiTools))]
PublicIcsAuthDep = Annotated[Auth | None, Depends(Accept(User, AiTools, NoToken()))]
UserPublicAuthDep = Annotated[Auth | None, Depends(Accept(User, NoToken()))]
CatalogAuthDep = Annotated[Auth | None, Depends(Accept(User, AiTools, Parser, NoToken()))]
VerifyParserDep = Annotated[Auth, Depends(Accept(Parser))]


def require_parser_or_admin(auth: Annotated[Auth, Depends(Accept(Parser, User))]) -> Auth:
    if auth.caller is None and "innohassle_admin" not in auth.user.roles:
        raise ForbiddenException()
    return auth


async def resolve_local_user(auth: Auth, users: SqlUserRepository) -> int:
    user_id = await users.fetch_user_id_or_create(auth.user)
    if user_id is None:
        raise IncorrectCredentialsException()
    return user_id


async def get_current_user_id(auth: UserDep, users: UserRepoDep) -> int:
    return await resolve_local_user(auth, users)


async def get_ai_current_user_id(auth: UserOrAiDep, users: UserRepoDep) -> int:
    return await resolve_local_user(auth, users)


CurrentUserIdDep = Annotated[int, Depends(get_current_user_id)]
AiCurrentUserIdDep = Annotated[int, Depends(get_ai_current_user_id)]
VerifyParserOrAdminDep = Annotated[Auth, Depends(require_parser_or_admin)]
