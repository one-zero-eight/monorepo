from typing import Annotated

from fastapi import Depends, HTTPException

from src.auth.accept import Accept, Auth, NoToken, ServiceJWT, TvJWT, UserJWT
from src.auth.claims import ServiceClaims, TvClaims, UserClaims
from src.auth.scopes import ADMIN_ROLE

__all__ = [
    "Accept",
    "AdminDep",
    "Auth",
    "NoToken",
    "PublicDep",
    "ServiceClaims",
    "ServiceJWT",
    "TvClaims",
    "TvJWT",
    "UserClaims",
    "UserDep",
    "UserJWT",
]

UserDep = Annotated[Auth, Depends(Accept(UserJWT()))]
PublicDep = Annotated[Auth | None, Depends(Accept(UserJWT(), NoToken()))]


def require_admin(auth: UserDep) -> Auth:
    if ADMIN_ROLE not in auth.user.roles:
        raise HTTPException(403, "User is not an admin")
    return auth


AdminDep = Annotated[Auth, Depends(require_admin)]
