"""
Music Room authentication on top of the shared InNoHassle dependencies.

Accepted Bearer credentials, checked in this order:
- the service `api_key` (e.g. Schedule service);
- the Music Room bot token, `<bot_token>` or `<telegram_id>:<bot_token>` on behalf of a Telegram user;
- an InNoHassle Accounts user token.
"""

__all__ = [
    "BookingRepoDep",
    "SessionDep",
    "UserRepoDep",
    "VerifiedDep",
    "VerifiedUserDep",
    "get_booking_repository",
    "get_session",
    "get_user_repository",
    "verify_request",
    "verify_request_with_user_id",
]

import secrets
from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession

from src.dependencies import IncorrectCredentialsException, bearer_scheme, get_innohassle_token_auth, parse_bot_token
from src.inh_accounts_sdk import inh_accounts
from src.music_room.config import settings
from src.music_room.exceptions import ForbiddenException
from src.music_room.modules.auth.schemas import (
    SucceedVerificationResult,
    VerificationResultWithUserId,
    VerificationSource,
)
from src.music_room.modules.bookings.repository import SqlBookingRepository
from src.music_room.modules.users.repository import SqlUserRepository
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


async def verify_request(
    user_repo: UserRepoDep,
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> SucceedVerificationResult:
    token = bearer.credentials if bearer else None
    if not token:
        raise IncorrectCredentialsException(no_credentials=True)

    if secrets.compare_digest(token.encode(), settings.api_key.get_secret_value().encode()):
        return SucceedVerificationResult(source=VerificationSource.API)

    bot_auth = parse_bot_token(token, settings.bot_token)
    if bot_auth is not None:
        user_id = None
        if bot_auth.telegram_id is not None:
            user_id = await user_repo.get_user_id(telegram_id=bot_auth.telegram_id)
        return SucceedVerificationResult(
            source=VerificationSource.BOT,
            telegram_id=bot_auth.telegram_id,
            user_id=user_id,
        )

    token_data = await get_innohassle_token_auth(bearer)
    # Telegram and email are taken from the current Accounts record, as they may change after the token was issued
    user_data = await inh_accounts.get_user(innohassle_id=token_data.innohassle_id)
    if user_data is None:
        raise IncorrectCredentialsException(no_credentials=False)
    telegram_id = user_data.telegram_info.id if user_data.telegram_info else None
    email = user_data.innopolis_info.email
    return SucceedVerificationResult(
        source=VerificationSource.USER,
        telegram_id=telegram_id,
        email=email,
        innohassle_id=token_data.innohassle_id,
        user_id=await user_repo.get_user_id(telegram_id=telegram_id, email=email),
    )


VerifiedDep = Annotated[SucceedVerificationResult, Depends(verify_request)]


def verify_request_with_user_id(verification: VerifiedDep) -> VerificationResultWithUserId:
    if verification.user_id is None:
        raise ForbiddenException()
    return VerificationResultWithUserId.model_validate(verification.model_dump())


VerifiedUserDep = Annotated[VerificationResultWithUserId, Depends(verify_request_with_user_id)]
