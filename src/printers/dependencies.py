"""Print and scan jobs belong to the Accounts user, not the Telegram chat."""

from typing import Annotated

from fastapi import Depends

from src.auth import Accept, Auth, ServiceJWT, UserDep, UserJWT

User = UserJWT()
Bot = ServiceJWT("printers/bot", act_sub="uid")

UserOrBotDep = Annotated[Auth, Depends(Accept(User, Bot))]


def get_current_user_id(auth: UserOrBotDep) -> str:
    return auth.user.uid


def get_debug_user_id(auth: UserDep) -> str:
    return auth.user.uid


CurrentUserIdDep = Annotated[str, Depends(get_current_user_id)]
DebugUserIdDep = Annotated[str, Depends(get_debug_user_id)]
