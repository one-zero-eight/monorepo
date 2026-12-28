from typing import Annotated

from fastapi import Depends, HTTPException

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserJWT
from src.common_sqlalchemy import AsyncSessionDep
from src.music_room.models import User as MusicUser
from src.music_room.modules.bookings.repository import SqlBookingRepository
from src.music_room.modules.users.repository import SqlUserRepository
from src.music_room.modules.users.schemas import UserStatus


def get_user_repository(session: AsyncSessionDep) -> SqlUserRepository:
    return SqlUserRepository(session)


def get_booking_repository(session: AsyncSessionDep) -> SqlBookingRepository:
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


async def resolve_actor(auth: Auth, users: SqlUserRepository) -> MusicUser:
    user = auth.user
    actor = await users.find_by_email(user.email)
    if actor is None:
        raise HTTPException(403, "Not enough permissions")
    # Refresh the contact even on reads: reminders must follow the signed Telegram link, not the registration snapshot.
    if actor.telegram_id != user.telegram_id and user.telegram_id is not None:
        await users.detach_telegram(user.telegram_id, except_user_id=actor.id)
    actor.telegram_id = user.telegram_id
    actor.alias = user.telegram_username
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
