"""Register the signed-in user using the Telegram account linked in Accounts."""

from fastapi import APIRouter
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute

from src.music_room.dependencies import BotActorDep, UserRepoDep
from src.music_room.exceptions import ForbiddenException, UserDidNotConnectTelegram, UserExists
from src.music_room.modules.users.schemas import CreateUser, UserStatus, ViewUser

router = APIRouter(tags=["Auth"], route_class=AutoDeriveResponsesAPIRoute)


@router.post("/auth/registration")
async def registration(user_repo: UserRepoDep, verification: BotActorDep) -> ViewUser:
    if verification.telegram_id is None:
        raise UserDidNotConnectTelegram()
    telegram_id = verification.telegram_id
    if verification.local_user_id is not None or await user_repo.get_user_id(telegram_id=telegram_id):
        raise UserExists()
    account = verification.auth.user
    user = CreateUser(
        email=account.email,
        alias=account.telegram_username,
        name=account.name,
        status=UserStatus.FREE,
        telegram_id=telegram_id,
    )
    created = await user_repo.create(user)
    verification.auth.audit_target("music-room.register", {"user_id": created.id})
    return created


@router.get("/auth/is_user_exists")
async def is_user_exists(
    user_repo: UserRepoDep, verification: BotActorDep, email: str | None = None, telegram_id: int | None = None
) -> bool:
    if (
        (email is None and telegram_id is None)
        or (email is not None and email != verification.email)
        or (telegram_id is not None and telegram_id != verification.telegram_id)
    ):
        raise ForbiddenException()
    return await user_repo.get_user_id(email=email, telegram_id=telegram_id) is not None
