"""Print and scan jobs belong to the Accounts user, not the Telegram chat."""

from typing import Annotated

from fastapi import Depends

from src.auth import Accept, Auth, ServiceJWT, UserJWT

User = UserJWT()
Bot = ServiceJWT("printers/bot", act_sub="uid")

UserOrBotDep = Annotated[Auth, Depends(Accept(User, Bot))]
