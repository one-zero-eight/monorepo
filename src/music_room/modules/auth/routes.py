"""Register the signed-in user using the Telegram account linked in Accounts."""

from fastapi import APIRouter, HTTPException
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute

from src.music_room.dependencies import UserOrBotDep, UserRepoDep
from src.music_room.exceptions import UserDidNotConnectTelegram, UserExists
from src.music_room.modules.users.schemas import CreateUser, UserStatus, ViewUser

router = APIRouter(tags=["Auth"], route_class=AutoDeriveResponsesAPIRoute)


@router.post("/auth/registration")
async def registration(user_repo: UserRepoDep, auth: UserOrBotDep) -> ViewUser:
    account = auth.user
    if account.telegram_id is None:
        raise UserDidNotConnectTelegram()
    if await user_repo.get_user_id(email=account.email, telegram_id=account.telegram_id) is not None:
        raise UserExists()
    user = CreateUser(
        email=account.email,
        alias=account.telegram_username,
        name=account.name,
        status=UserStatus.FREE,
        telegram_id=account.telegram_id,
    )
    return await user_repo.create(user)


@router.get("/auth/is_user_exists")
async def is_user_exists(
    user_repo: UserRepoDep, auth: UserOrBotDep, email: str | None = None, telegram_id: int | None = None
) -> bool:
    if (
        (email is None and telegram_id is None)
        or (email is not None and email != auth.user.email)
        or (telegram_id is not None and telegram_id != auth.user.telegram_id)
    ):
        raise HTTPException(403, "Not enough permissions")
    return await user_repo.get_user_id(email=email, telegram_id=telegram_id) is not None
