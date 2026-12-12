__all__ = [
    "INH_TOKEN_AUTH",
    "OPTIONAL_INH_TOKEN_AUTH",
    "BotTokenAuth",
    "get_innohassle_token_auth",
    "get_optional_innohassle_token_auth",
    "has_service_scope",
    "parse_bot_token",
    "service_token_scopes",
]

import secrets
from dataclasses import dataclass
from typing import Annotated, ClassVar

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from joserfc.errors import JoseError
from pydantic import SecretStr

from src.inh_accounts_sdk import UserTokenData, inh_accounts
from src.logging_ import logger

bearer_scheme = HTTPBearer(
    scheme_name="Bearer",
    description=(
        "Token from [InNoHassle Accounts](https://innohassle.ru/account/token) (`JWT`).\n\n"
        "When **`accounts.mock`** is enabled (development-only; gated in settings): the Bearer "
        "credential may instead be JSON with `innohassle_id`, `email`, and optional `telegram_id` "
        "(same shape as user token payload; see **`UserTokenData`** in schemas)."
    ),
    bearerFormat="JWT",
    auto_error=False,  # We'll handle error manually
)


class IncorrectCredentialsException(HTTPException):
    """
    HTTP_401_UNAUTHORIZED
    """

    def __init__(self, no_credentials: bool = False):
        if no_credentials:
            super().__init__(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Credentials not provided",
                headers={"WWW-Authenticate": "Bearer"},
            )
        else:
            super().__init__(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unable to verify credentials",
            )

    responses: ClassVar = {401: {"description": "Unable to verify credentials OR Credentials not provided"}}


class NotAdminException(HTTPException):
    """
    HTTP_403_FORBIDDEN
    """

    def __init__(self):
        super().__init__(status_code=status.HTTP_403_FORBIDDEN, detail=self.responses[403]["description"])

    responses: ClassVar = {403: {"description": "You are not an admin, not allowed to access this endpoint"}}


@dataclass(frozen=True)
class BotTokenAuth:
    """Request authenticated with a Telegram bot token, optionally on behalf of a Telegram user."""

    telegram_id: int | None


def parse_bot_token(token: str, bot_token: SecretStr) -> BotTokenAuth | None:
    """
    Recognize `<bot_token>` and `<telegram_id>:<bot_token>` Bearer credentials of a service's own Telegram bot.

    Returns None when `token` is not a bot token, so callers can try other credentials.
    A bot token with a malformed Telegram ID prefix is rejected.
    """
    expected = bot_token.get_secret_value().encode()
    if secrets.compare_digest(token.encode(), expected):
        return BotTokenAuth(telegram_id=None)
    prefix, separator, rest = token.partition(":")
    if not separator or not secrets.compare_digest(rest.encode(), expected):
        return None
    if not prefix.isascii() or not prefix.isdigit():
        raise IncorrectCredentialsException(no_credentials=False)
    try:
        telegram_id = int(prefix)
    except ValueError as error:
        raise IncorrectCredentialsException(no_credentials=False) from error
    # Music Room persists Telegram IDs as PostgreSQL BIGINT. Out-of-range IDs are invalid credentials.
    if telegram_id > 2**63 - 1:
        raise IncorrectCredentialsException(no_credentials=False)
    return BotTokenAuth(telegram_id=telegram_id)


def service_token_scopes(token: str) -> list[str] | None:
    """Scopes of a valid InNoHassle Accounts service JWT; None if `token` is not one."""
    try:
        claims = inh_accounts._get_jwt_claims(token)
    except JoseError:
        return None
    return str(claims.get("scope") or "").split()


def has_service_scope(token: str, scope: str) -> bool:
    """
    Whether `token` is a valid InNoHassle Accounts service JWT whose `scope` claim contains exactly `scope`.

    Prefixed scopes (e.g. `users:<id>` from `generate-service-token?only_for_me=true`) do not match `users`.
    """
    scopes = service_token_scopes(token)
    return scopes is not None and scope in scopes


async def get_innohassle_token_auth(
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> UserTokenData:
    if bearer is None:
        raise IncorrectCredentialsException(no_credentials=True)
    token = bearer.credentials
    if not token:
        raise IncorrectCredentialsException(no_credentials=True)
    token_data = inh_accounts.decode_user_token(token)
    if token_data is None:
        raise IncorrectCredentialsException(no_credentials=False)
    return token_data


INH_TOKEN_AUTH = Annotated[UserTokenData, Depends(get_innohassle_token_auth)]
"Dependency to get current user authentication data from InNoHassle Accounts Token"


async def get_optional_innohassle_token_auth(
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> UserTokenData | None:
    if bearer is None:
        return None
    token = bearer.credentials
    if not token:
        return None
    token_data = inh_accounts.decode_user_token(token)
    return token_data


OPTIONAL_INH_TOKEN_AUTH = Annotated[UserTokenData | None, Depends(get_optional_innohassle_token_auth)]
"Dependency to get optional user authentication data from InNoHassle Accounts Token"


async def ensure_innohassle_admin(auth: INH_TOKEN_AUTH):
    innohassle_user = await inh_accounts.get_user(innohassle_id=auth.innohassle_id)
    if not innohassle_user or not innohassle_user.innohassle_admin:
        logger.warning(
            f"User {auth.innohassle_id} ({auth.email}) is not an admin, but tried to access admin-only endpoint"
        )
        raise NotAdminException()
    return auth


INH_ADMIN_AUTH = Annotated[UserTokenData, Depends(ensure_innohassle_admin)]
"Dependency to get current user authentication data from InNoHassle Accounts Token and ensure he is an admin"
