"""Print and scan jobs belong to the Accounts user, not the Telegram chat."""

from typing import Annotated

from fastapi import Depends

from src.auth import Accept, Auth, ServiceJWT, UserJWT

User = UserJWT()
Bot = ServiceJWT("printers/bot", act_sub="uid")

BotAuthDep = Annotated[Auth, Depends(Accept(User, Bot))]
UserAuthDep = Annotated[Auth, Depends(Accept(User))]


def get_current_user_id(auth: BotAuthDep) -> str:
    return auth.user.uid


def get_debug_user_id(auth: UserAuthDep) -> str:
    return auth.user.uid


CurrentUserIdDep = Annotated[str, Depends(get_current_user_id)]
DebugUserIdDep = Annotated[str, Depends(get_debug_user_id)]
