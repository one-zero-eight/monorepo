__all__ = ["BotTokenDep"]

from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials

from src.dependencies import BotTokenAuth, IncorrectCredentialsException, bearer_scheme, parse_bot_token
from src.music_room_bot.config import settings


def verify_bot_token(
    bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> BotTokenAuth:
    """Accept only the bot's own token, which the Music Room API uses to call the bot."""
    token = bearer.credentials if bearer else None
    if not token:
        raise IncorrectCredentialsException(no_credentials=True)
    bot_auth = parse_bot_token(token, settings.bot_token)
    if bot_auth is None:
        raise IncorrectCredentialsException(no_credentials=False)
    return bot_auth


BotTokenDep = Annotated[BotTokenAuth, Depends(verify_bot_token)]
