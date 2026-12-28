"""
Printers authentication on top of the shared InNoHassle dependencies.

Accepted Bearer credentials:
- the Printers bot token on behalf of a Telegram user, `<telegram_id>:<bot_token>`;
- an InNoHassle Accounts user token.
"""

__all__ = ["CurrentUserIdDep", "get_current_user_auth"]

from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials

from src.dependencies import IncorrectCredentialsException, bearer_scheme, get_innohassle_token_auth, parse_bot_token
from src.inh_accounts_sdk import inh_accounts
from src.printers.config import settings


async def get_current_user_auth(
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> str:
    """
    Returns InNoHassle Accounts user id
    """
    token = bearer.credentials if bearer else None
    if not token:
        raise IncorrectCredentialsException(no_credentials=True)

    bot_auth = parse_bot_token(token, settings.bot_token)
    if bot_auth is not None:
        if bot_auth.telegram_id is None:
            raise IncorrectCredentialsException(no_credentials=False)
        innohassle_user = await inh_accounts.get_user(telegram_id=bot_auth.telegram_id)
        if innohassle_user is None:
            raise IncorrectCredentialsException(no_credentials=False)
        return innohassle_user.id

    token_data = await get_innohassle_token_auth(bearer)
    return token_data.innohassle_id


CurrentUserIdDep = Annotated[str, Depends(get_current_user_auth)]
