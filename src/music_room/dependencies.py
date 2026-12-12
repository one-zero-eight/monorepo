from collections.abc import AsyncGenerator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserClaims, UserDep, UserJWT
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
S2SDep = Annotated[Auth, Depends(Accept(S2S))]


@dataclass(frozen=True)
class MusicActor:
    user: UserClaims
    local_user_id: int | None
    status: UserStatus

    @property
    def user_id(self) -> int:
        if self.local_user_id is None:
            raise HTTPException(403, "Not enough permissions")
        return self.local_user_id


async def resolve_actor(auth: Auth, users: SqlUserRepository) -> MusicActor:
    telegram_id = auth.user.telegram_id
    email = auth.user.email
    email_id = await users.get_user_id(email=email)
    telegram_user_id = await users.get_user_id(telegram_id=telegram_id) if telegram_id is not None else None
    if email_id is not None and telegram_user_id is not None and email_id != telegram_user_id:
        raise HTTPException(403, "Not enough permissions")
    user_id = email_id if email_id is not None else telegram_user_id
    status = await users.get_status(user_id) if user_id is not None else UserStatus.FREE
    if auth.via_ai and status in (UserStatus.ADMIN, UserStatus.LORD):
        status = UserStatus.FREE
    return MusicActor(auth.user, user_id, status)


async def get_bot_actor(auth: UserOrBotDep, users: UserRepoDep) -> MusicActor:
    return await resolve_actor(auth, users)


async def get_actor(auth: UserOrBotOrAiDep, users: UserRepoDep) -> MusicActor:
    return await resolve_actor(auth, users)


async def get_user_actor(auth: UserDep, users: UserRepoDep) -> MusicActor:
    return await resolve_actor(auth, users)


BotActorDep = Annotated[MusicActor, Depends(get_bot_actor)]
ActorDep = Annotated[MusicActor, Depends(get_actor)]
UserActorDep = Annotated[MusicActor, Depends(get_user_actor)]


def require_role(actor: MusicActor, roles: frozenset[UserStatus]) -> None:
    if actor.status not in roles:
        raise HTTPException(403, "Not enough permissions")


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
    require_role(actor, frozenset({UserStatus.ADMIN, UserStatus.LORD}))
