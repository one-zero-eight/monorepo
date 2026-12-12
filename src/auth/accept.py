import json
from dataclasses import dataclass
from typing import Annotated, ClassVar, Literal

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.auth.claims import Claims, ServiceClaims, TvClaims, UserClaims
from src.auth.scopes import ServiceScope
from src.logging_ import logger

bearer_scheme = HTTPBearer(
    scheme_name="Bearer",
    auto_error=False,
    description="Gateway API key or local JWT from POST /accounts/v0/dev/internal-token",
)
BearerDep = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)]


class IncorrectCredentialsException(HTTPException):
    def __init__(self, no_credentials: bool = False):
        super().__init__(
            status_code=401,
            detail="Credentials not provided" if no_credentials else "Unable to verify credentials",
            headers={"WWW-Authenticate": "Bearer"} if no_credentials else None,
        )

    responses: ClassVar = {401: {"description": "Unable to verify credentials OR Credentials not provided"}}


@dataclass(frozen=True)
class Auth:
    claims: Claims

    @property
    def user(self) -> UserClaims:
        if isinstance(self.claims, UserClaims):
            return self.claims
        if isinstance(self.claims, ServiceClaims) and self.claims.actor is not None:
            return self.claims.actor
        raise HTTPException(403, "A signed user is required")

    @property
    def caller(self) -> str | None:
        return self.claims.sub if isinstance(self.claims, ServiceClaims) else None

    def has_scope(self, scope: str) -> bool:
        return isinstance(self.claims, ServiceClaims) and scope in self.claims.scopes

    def require_owner(self, uid: str) -> None:
        if isinstance(self.claims, ServiceClaims) and self.claims.act_sub not in ("all", uid):
            raise HTTPException(403, "This key is bound to another user")

    def audit_target(self, operation: str, target: dict[str, str | int], *, actor: UserClaims | None = None) -> None:
        logger.info(
            "Service target %s",
            json.dumps(
                {
                    **audit_fields(self.claims),
                    "operation": operation,
                    "target": target,
                    "actor": actor.uid if actor else None,
                }
            ),
        )


def audit_fields(claims: Claims | None) -> dict:
    service = claims if isinstance(claims, ServiceClaims) else None
    return {
        "sub": claims.uid if isinstance(claims, UserClaims) else service.sub if service else None,
        "client_id": claims.client_id if isinstance(claims, (ServiceClaims, TvClaims)) else None,
        "act_sub": service.act_sub if service else None,
    }


@dataclass(frozen=True)
class UserJWT:
    def matches(self, claims: Claims | None) -> bool:
        return isinstance(claims, UserClaims)

    def __str__(self) -> str:
        return "UserJWT"


@dataclass(frozen=True)
class TvJWT:
    def matches(self, claims: Claims | None) -> bool:
        return isinstance(claims, TvClaims)

    def __str__(self) -> str:
        return "TvJWT"


@dataclass(frozen=True)
class NoToken:
    def matches(self, claims: Claims | None) -> bool:
        return claims is None

    def __str__(self) -> str:
        return "NoToken"


@dataclass(frozen=True)
class ServiceJWT:
    scope: str
    act_sub: Literal["all", "uid"]

    def __post_init__(self) -> None:
        ServiceScope(self.scope)
        if self.act_sub not in ("all", "uid"):
            raise ValueError("Expected all or uid")

    def matches(self, claims: Claims | None) -> bool:
        return (
            isinstance(claims, ServiceClaims)
            and self.scope in claims.scopes
            and (claims.act_sub == "all") == (self.act_sub == "all")
        )

    def __str__(self) -> str:
        return f"ServiceJWT({self.scope}, act_sub={self.act_sub})"


type Option = UserJWT | ServiceJWT | TvJWT | NoToken


@dataclass(frozen=True)
class Alternatives:
    options: tuple[Option, ...]

    def __init__(self, *options: Option):
        if not options or len(set(options)) != len(options):
            raise ValueError("Expected distinct authentication alternatives")
        object.__setattr__(self, "options", options)

    async def verify(self, request: Request, bearer: BearerDep) -> Auth | None:
        from src.accounts_runtime import request_accounts

        headers = request.headers.getlist("Authorization")
        claims = None
        if len(headers) == 1 and bearer and bearer.credentials:
            claims = await request_accounts(request).verify(bearer.credentials)
        invalid = bool(headers) and claims is None
        matched = None if invalid else next((option for option in self.options if option.matches(claims)), None)
        logger.info(
            "Service authorization %s",
            json.dumps(
                {
                    **audit_fields(claims),
                    "accepted": str(matched) if matched else None,
                    "operation": request.scope["route"].path,
                }
            ),
        )
        if matched is None:
            if claims is None:
                raise IncorrectCredentialsException(no_credentials=not headers)
            raise HTTPException(403, "Expected one of: " + ", ".join(map(str, self.options)))
        return Auth(claims) if claims else None


def Accept(*options: Option):  # noqa: N802 - matches FastAPI dependency declarations
    # fastapi-derive-responses inspects function source and cannot inspect callable instances.
    return Alternatives(*options).verify
