"""Room Booking policies: user/AI, explicit S2S actors, and the separate Room TV audience."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Query

from src.accounts_runtime import AccountsDep
from src.auth import Accept, Auth, ServiceJWT, TvClaims, TvJWT, UserClaims, UserJWT
from src.auth.accept import IncorrectCredentialsException
from src.auth.scopes import ACCOUNTS_ID_PATTERN
from src.dependencies import INH_TOKEN_AUTH
from src.room_booking.config_schema import Room
from src.room_booking.modules.rooms.repository import room_repository

VerifiedDep = INH_TOKEN_AUTH
User = UserJWT()
AiTools = ServiceJWT("room-booking/ai-tools", act_sub="uid")
S2S = ServiceJWT("room-booking/s2s", act_sub="all")

UserOrAiAuthDep = Annotated[Auth, Depends(Accept(User, AiTools))]
S2SDep = Annotated[Auth, Depends(Accept(S2S))]


def current_user(auth: UserOrAiAuthDep) -> UserClaims:
    return auth.user


UserOrAiDep = Annotated[UserClaims, Depends(current_user)]


async def s2s_actor(
    auth: S2SDep,
    accounts: AccountsDep,
    actor_user_id: Annotated[str, Query(pattern=f"^{ACCOUNTS_ID_PATTERN}$")],
) -> UserClaims:
    account = await accounts.get_user(innohassle_id=actor_user_id)
    if account is None or account.id != actor_user_id:
        raise HTTPException(403, "Accounts actor is unavailable")
    actor = account.user_claims()
    auth.audit_target("room-booking.actor", {"actor_user_id": actor_user_id}, actor=actor)
    return actor


S2SActorDep = Annotated[UserClaims, Depends(s2s_actor)]


@dataclass(frozen=True)
class BookingViewer:
    user: UserClaims | None
    room: Room | None


RoomTvOrUserAuthDep = Annotated[Auth, Depends(Accept(User, TvJWT()))]


def room_tv_or_user(auth: RoomTvOrUserAuthDep) -> BookingViewer:
    if not isinstance(auth.claims, TvClaims):
        return BookingViewer(user=auth.user, room=None)
    room = room_repository.get_by_id(auth.claims.room_id)
    if room is None:
        raise IncorrectCredentialsException()
    return BookingViewer(user=None, room=room)


VerifiedOrRoomTvDep = Annotated[BookingViewer, Depends(room_tv_or_user)]
