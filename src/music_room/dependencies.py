from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserClaims, UserJWT
from src.music_room.exceptions import ForbiddenException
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

BotAuthDep = Annotated[Auth, Depends(Accept(User, Bot))]
UserAuthDep = Annotated[Auth, Depends(Accept(User))]
UserBotAiAuthDep = Annotated[Auth, Depends(Accept(User, Bot, AiTools))]
PublicAuthDep = Annotated[Auth | None, Depends(Accept(User, NoToken()))]
PublicBotAuthDep = Annotated[Auth | None, Depends(Accept(User, Bot, NoToken()))]
PublicBotAiAuthDep = Annotated[Auth | None, Depends(Accept(User, Bot, AiTools, NoToken()))]
MusicS2SDep = Annotated[Auth, Depends(Accept(S2S))]


@dataclass(frozen=True)
class MusicActor:
    user: UserClaims
    local_user_id: int | None
    own_bookings_only: bool

    @property
    def user_id(self) -> int:
        if self.local_user_id is None:
            raise ForbiddenException()
        return self.local_user_id


async def resolve_actor(auth: Auth, users: SqlUserRepository) -> MusicActor:
    telegram_id = auth.user.telegram_id
    email = auth.user.email
    email_id = await users.get_user_id(email=email)
    telegram_user_id = await users.get_user_id(telegram_id=telegram_id) if telegram_id is not None else None
    if email_id is not None and telegram_user_id is not None and email_id != telegram_user_id:
        raise ForbiddenException()
    return MusicActor(
        auth.user,
        email_id if email_id is not None else telegram_user_id,
        own_bookings_only=auth.has_scope(AiTools.scope),
    )


async def get_bot_actor(auth: BotAuthDep, users: UserRepoDep) -> MusicActor:
    return await resolve_actor(auth, users)


async def get_actor(auth: UserBotAiAuthDep, users: UserRepoDep) -> MusicActor:
    return await resolve_actor(auth, users)


async def get_user_actor(auth: UserAuthDep, users: UserRepoDep) -> MusicActor:
    return await resolve_actor(auth, users)


BotActorDep = Annotated[MusicActor, Depends(get_bot_actor)]
ActorDep = Annotated[MusicActor, Depends(get_actor)]
UserActorDep = Annotated[MusicActor, Depends(get_user_actor)]


async def require_role(actor: MusicActor, users: SqlUserRepository, roles: frozenset[UserStatus]) -> None:
    if await users.get_status(actor.user_id) not in roles:
        raise ForbiddenException()


async def check_lookup(
    actor: MusicActor, users: SqlUserRepository, *, telegram_id: int | None, email: str | None, alias: str | None
) -> None:
    """Own lookups need no admin role; every supplied selector must be own."""
    own = await users.get_user(actor.local_user_id)
    if any((telegram_id is not None, email is not None, alias is not None)) and (
        (telegram_id is None or telegram_id == actor.user.telegram_id)
        and (email is None or email == actor.user.email)
        and (alias is None or (own is not None and alias == own.alias))
    ):
        return
    await require_role(actor, users, frozenset({UserStatus.ADMIN, UserStatus.LORD}))
