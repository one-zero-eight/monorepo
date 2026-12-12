from typing import Annotated, ClassVar

from fastapi import Depends, HTTPException

from src.auth import Accept, Auth, NoToken, UserClaims, UserJWT


class NotAdminException(HTTPException):
    def __init__(self):
        super().__init__(status_code=403, detail=self.responses[403]["description"])

    responses: ClassVar = {403: {"description": "You are not an admin, not allowed to access this endpoint"}}


UserDep = Annotated[Auth, Depends(Accept(UserJWT()))]
PublicDep = Annotated[Auth | None, Depends(Accept(UserJWT(), NoToken()))]


def current_user(auth: UserDep) -> UserClaims:
    return auth.user


def optional_user(auth: PublicDep) -> UserClaims | None:
    return auth.user if auth else None


INH_TOKEN_AUTH = Annotated[UserClaims, Depends(current_user)]
OPTIONAL_INH_TOKEN_AUTH = Annotated[UserClaims | None, Depends(optional_user)]


async def ensure_innohassle_admin(auth: INH_TOKEN_AUTH) -> UserClaims:
    if "innohassle_admin" not in auth.roles:
        raise NotAdminException()
    return auth


INH_ADMIN_AUTH = Annotated[UserClaims, Depends(ensure_innohassle_admin)]
