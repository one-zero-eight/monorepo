"""Register Music Room users through their linked InNoHassle Accounts Telegram identity."""

__all__ = ["router"]

from fastapi import APIRouter
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute

from src.inh_accounts_sdk import inh_accounts
from src.music_room.dependencies import UserRepoDep, VerifiedDep
from src.music_room.exceptions import ForbiddenException, UserDidNotConnectTelegram, UserExists
from src.music_room.modules.auth.schemas import VerificationSource
from src.music_room.modules.users.schemas import CreateUser, UserStatus, ViewUser

router = APIRouter(tags=["Auth"], route_class=AutoDeriveResponsesAPIRoute)


@router.post("/auth/registration")
async def registration(user_repo: UserRepoDep, verification: VerifiedDep) -> ViewUser:
    if verification.source == VerificationSource.API or (
        verification.source == VerificationSource.BOT and verification.telegram_id is None
    ):
        raise ForbiddenException()
    if verification.telegram_id is None:
        raise UserDidNotConnectTelegram()

    if verification.source == VerificationSource.USER:
        user_from_innohassle = await inh_accounts.get_user(innohassle_id=verification.innohassle_id)
    else:
        user_from_innohassle = await inh_accounts.get_user(telegram_id=verification.telegram_id)
    if user_from_innohassle is None or user_from_innohassle.telegram_info is None:
        raise UserDidNotConnectTelegram()

    if (
        await user_repo.get_user_id(
            telegram_id=user_from_innohassle.telegram_info.id, email=user_from_innohassle.innopolis_info.email
        )
        is not None
    ):
        raise UserExists()

    user = CreateUser(
        email=user_from_innohassle.innopolis_info.email,
        alias=user_from_innohassle.telegram_info.username,
        name=user_from_innohassle.innopolis_info.name,
        status=UserStatus.FREE,
        telegram_id=user_from_innohassle.telegram_info.id,
    )
    return await user_repo.create(user)


@router.get("/auth/is_user_exists")
async def is_user_exists(
    user_repo: UserRepoDep, verification: VerifiedDep, email: str | None = None, telegram_id: int | None = None
) -> bool:
    if verification.source == VerificationSource.USER:
        raise ForbiddenException()
    if verification.source == VerificationSource.BOT and telegram_id != verification.telegram_id:
        raise ForbiddenException()
    user_id = await user_repo.get_user_id(email=email, telegram_id=telegram_id)
    return user_id is not None
