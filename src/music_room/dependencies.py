from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.exc import MultipleResultsFound
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserJWT
from src.music_room.models import User as MusicUser
from src.music_room.modules.bookings.repository import SqlBookingRepository
from src.music_room.modules.users.repository import SqlUserRepository
from src.music_room.modules.users.schemas import UserStatus
from src.music_room.storage import SQLAlchemyStorage


async def get_session(request: Request) -> AsyncGenerator[AsyncSession]:
    storage: SQLAlchemyStorage = request.app.state.sql_storage
    async with storage.sessionmaker() as session, session.begin():
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]


def get_user_repository(session: SessionDep) -> SqlUserRepository:
    return SqlUserRepository(session)


def get_booking_repository(session: SessionDep) -> SqlBookingRepository:
    return SqlBookingRepository(session)


UserRepoDep = Annotated[SqlUserRepository, Depends(get_user_repository)]
BookingRepoDep = Annotated[SqlBookingRepository, Depends(get_booking_repository)]
User = UserJWT()
Bot = ServiceJWT("music-room/bot", act_sub="uid")
AiTools = ServiceJWT("music-room/ai-tools", act_sub="uid")
S2S = ServiceJWT("music-room/s2s", act_sub="all")

UserOrBotDep = Annotated[Auth, Depends(Accept(User, Bot))]
UserOrBotOrAiDep = Annotated[Auth, Depends(Accept(User, Bot, AiTools))]
PublicOrBotDep = Annotated[Auth | None, Depends(Accept(User, Bot, NoToken()))]
PublicOrBotOrAiDep = Annotated[Auth | None, Depends(Accept(User, Bot, AiTools, NoToken()))]
UserOrS2SDep = Annotated[Auth, Depends(Accept(User, S2S))]
PublicOrS2SDep = Annotated[Auth | None, Depends(Accept(User, S2S, NoToken()))]
UserOrBotOrS2SDep = Annotated[Auth, Depends(Accept(User, Bot, S2S))]


async def find_actor(auth: Auth, users: SqlUserRepository) -> MusicUser | None:
    user = auth.user
    try:
        return await users.find_by_identity(user.email, user.telegram_id)
    except MultipleResultsFound as error:
        raise HTTPException(403, "Conflicting Music Room identities") from error


async def resolve_actor(auth: Auth, users: SqlUserRepository) -> MusicUser:
    actor = await find_actor(auth, users)
    if actor is None:
        raise HTTPException(403, "Not enough permissions")
    return actor


def actor_status(auth: Auth, actor: MusicUser) -> UserStatus:
    status = UserStatus(actor.status)
    if auth.via_ai and status in (UserStatus.ADMIN, UserStatus.LORD):
        return UserStatus.FREE
    return status


async def require_role(auth: Auth, users: SqlUserRepository, roles: frozenset[UserStatus]) -> None:
    actor = await resolve_actor(auth, users)
    if actor_status(auth, actor) not in roles:
        raise HTTPException(403, "Not enough permissions")
