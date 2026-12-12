from typing import Annotated

from fastapi import Depends, HTTPException

from src.auth.accept import Accept, Auth, NoToken, ServiceJWT, TvJWT, UserJWT
from src.auth.claims import ServiceClaims, TvClaims, UserClaims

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
    if "innohassle_admin" not in auth.user.roles:
        raise HTTPException(403, "You are not an admin, not allowed to access this endpoint")
    return auth


AdminDep = Annotated[Auth, Depends(require_admin)]
