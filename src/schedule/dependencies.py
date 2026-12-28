from typing import Annotated

import httpx
from fastapi import Depends, HTTPException, Request

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserDep, UserJWT
from src.clients.events import EventsClient
from src.clients.music_room import MusicRoomClient
from src.clients.room_booking import RoomBookingClient
from src.common_fastapi import IntegrationDisabled
from src.common_sqlalchemy import AsyncSessionDep
from src.schedule.exceptions import ObjectNotFound
from src.schedule.modules.event_groups.repository import SqlEventGroupRepository
from src.schedule.modules.schedule_assistant.client import ScheduleAssistantClient
from src.schedule.modules.tags.repository import SqlTagRepository
from src.schedule.modules.users.repository import SqlUserRepository
from src.schedule.modules.users.schemas import ViewUser


async def get_schedule_assistant(request: Request) -> ScheduleAssistantClient:
    return request.app.state.schedule_assistant


ScheduleAssistantDep = Annotated[ScheduleAssistantClient, Depends(get_schedule_assistant)]


async def get_events(request: Request) -> EventsClient:
    client = request.app.state.events
    if client is None:
        raise IntegrationDisabled("Events")
    return client


async def get_music_room(request: Request) -> MusicRoomClient:
    client = request.app.state.music_room
    if client is None:
        raise IntegrationDisabled("Music Room")
    return client


async def get_room_booking(request: Request) -> RoomBookingClient:
    client = request.app.state.room_booking
    if client is None:
        raise IntegrationDisabled("Room Booking")
    return client


async def get_sport_http(request: Request) -> httpx.AsyncClient:
    client = request.app.state.sport_http
    if client is None:
        raise IntegrationDisabled("Sport")
    return client


EventsDep = Annotated[EventsClient, Depends(get_events)]
MusicRoomDep = Annotated[MusicRoomClient, Depends(get_music_room)]
RoomBookingDep = Annotated[RoomBookingClient, Depends(get_room_booking)]
SportHttpDep = Annotated[httpx.AsyncClient, Depends(get_sport_http)]


def get_user_repository(session: AsyncSessionDep) -> SqlUserRepository:
    return SqlUserRepository(session)


def get_tag_repository(session: AsyncSessionDep) -> SqlTagRepository:
    return SqlTagRepository(session)


def get_event_group_repository(session: AsyncSessionDep) -> SqlEventGroupRepository:
    return SqlEventGroupRepository(session)


UserRepoDep = Annotated[SqlUserRepository, Depends(get_user_repository)]
TagRepoDep = Annotated[SqlTagRepository, Depends(get_tag_repository)]
EventGroupRepoDep = Annotated[SqlEventGroupRepository, Depends(get_event_group_repository)]


User = UserJWT()
AiTools = ServiceJWT("schedule/ai-tools", act_sub="uid")
Parser = ServiceJWT("schedule/import-schedule", act_sub="all")

UserOrAiDep = Annotated[Auth, Depends(Accept(User, AiTools))]
PublicOrAiOrParserDep = Annotated[Auth | None, Depends(Accept(User, AiTools, Parser, NoToken()))]
ParserDep = Annotated[Auth, Depends(Accept(Parser))]


def require_parser_or_admin(auth: Annotated[Auth, Depends(Accept(Parser, User))]) -> Auth:
    if not (auth.caller or auth.is_admin):
        raise HTTPException(403, "Access denied, not enough permissions")
    return auth


ParserOrAdminDep = Annotated[Auth, Depends(require_parser_or_admin)]


async def get_local_user_id(auth: UserDep, users: UserRepoDep) -> int:
    user_id = await users.fetch_user_id_or_create(auth.user)
    if user_id is None:
        raise HTTPException(409, "Schedule profile conflicts with another Accounts identity")
    return user_id


LocalUserIdDep = Annotated[int, Depends(get_local_user_id)]


async def get_local_user(user_id: LocalUserIdDep, users: UserRepoDep) -> ViewUser:
    user = await users.read(user_id)
    if user is None:
        raise ObjectNotFound()
    return user


async def get_local_user_or_ai(auth: UserOrAiDep, users: UserRepoDep) -> ViewUser:
    """
    :raises HTTPException: 404 Object not found
    :raises HTTPException: 409 Schedule profile conflicts with another Accounts identity
    """
    user_id = await get_local_user_id(auth, users)
    return await get_local_user(user_id, users)


LocalUserDep = Annotated[ViewUser, Depends(get_local_user)]
LocalUserOrAiDep = Annotated[ViewUser, Depends(get_local_user_or_ai)]
