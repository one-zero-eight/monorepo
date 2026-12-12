from collections.abc import AsyncIterator
from typing import Annotated

import httpx
from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserClaims, UserDep, UserJWT
from src.clients.events import EventsClient
from src.clients.music_room import MusicRoomClient
from src.clients.room_booking import RoomBookingClient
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


async def get_schedule_assistant(request: Request) -> ScheduleAssistantClient:
    return request.app.state.schedule_assistant


ScheduleAssistantDep = Annotated[ScheduleAssistantClient, Depends(get_schedule_assistant)]


async def get_events(request: Request) -> EventsClient:
    if request.app.state.events is None:
        raise HTTPException(404, "Events are not configured")
    return request.app.state.events


async def get_music_room(request: Request) -> MusicRoomClient:
    if request.app.state.music_room is None:
        raise HTTPException(404, "Music room is not configured")
    return request.app.state.music_room


async def get_room_booking(request: Request) -> RoomBookingClient:
    if request.app.state.room_booking is None:
        raise HTTPException(404, "Room booking service is not configured")
    return request.app.state.room_booking


async def get_sport_http(request: Request) -> httpx.AsyncClient:
    return request.app.state.sport_http


EventsDep = Annotated[EventsClient, Depends(get_events)]
MusicRoomDep = Annotated[MusicRoomClient, Depends(get_music_room)]
RoomBookingDep = Annotated[RoomBookingClient, Depends(get_room_booking)]
SportHttpDep = Annotated[httpx.AsyncClient, Depends(get_sport_http)]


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

UserOrAiDep = Annotated[Auth, Depends(Accept(User, AiTools))]
PublicOrAiDep = Annotated[Auth | None, Depends(Accept(User, AiTools, NoToken()))]
PublicOrAiOrParserDep = Annotated[Auth | None, Depends(Accept(User, AiTools, Parser, NoToken()))]
ParserDep = Annotated[Auth, Depends(Accept(Parser))]


def require_parser_or_admin(auth: Annotated[Auth, Depends(Accept(Parser, User))]) -> Auth:
    if auth.caller is None and "innohassle_admin" not in auth.user.roles:
        raise HTTPException(403, "Access denied, not enough permissions")
    return auth


async def resolve_local_user(user: UserClaims, users: SqlUserRepository) -> int:
    user_id = await users.fetch_user_id_or_create(user)
    if user_id is None:
        raise HTTPException(401, "Unable to verify credentials")
    return user_id


async def get_current_user_id(auth: UserDep, users: UserRepoDep) -> int:
    return await resolve_local_user(auth.user, users)


async def get_ai_current_user_id(auth: UserOrAiDep, users: UserRepoDep) -> int:
    return await resolve_local_user(auth.user, users)


CurrentUserIdDep = Annotated[int, Depends(get_current_user_id)]
AiCurrentUserIdDep = Annotated[int, Depends(get_ai_current_user_id)]
ParserOrAdminDep = Annotated[Auth, Depends(require_parser_or_admin)]
