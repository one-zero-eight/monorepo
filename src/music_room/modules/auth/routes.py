"""Register the signed-in user using the Telegram account linked in Accounts."""

from fastapi import APIRouter
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute

from src.music_room.dependencies import UserOrBotDep, UserRepoDep
from src.music_room.exceptions import UserDidNotConnectTelegram
from src.music_room.modules.users.schemas import CreateUser, UserStatus, ViewUser

router = APIRouter(tags=["Auth"], route_class=AutoDeriveResponsesAPIRoute)


@router.post("/auth/registration")
async def registration(user_repo: UserRepoDep, auth: UserOrBotDep) -> ViewUser:
    account = auth.user
    if account.telegram_id is None:
        raise UserDidNotConnectTelegram()
    user = CreateUser(
        email=account.email,
        alias=account.telegram_username,
        name=account.name,
        status=UserStatus.FREE,
        telegram_id=account.telegram_id,
    )
    return await user_repo.create(user)
