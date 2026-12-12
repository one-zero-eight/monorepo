from typing import Annotated

from fastapi import Depends

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserJWT

User = UserJWT()
AiTools = ServiceJWT("maps/ai-tools", act_sub="uid")

PublicOrAiDep = Annotated[Auth | None, Depends(Accept(User, AiTools, NoToken()))]
PublicAuthDep = Annotated[Auth | None, Depends(Accept(User, NoToken()))]
