from typing import Annotated

from fastapi import Depends

from src.auth import Accept, Auth, ServiceJWT, UserJWT

User = UserJWT()
AiTools = ServiceJWT("when2meet/ai-tools", act_sub="uid")

UserOrAiDep = Annotated[Auth, Depends(Accept(User, AiTools))]
