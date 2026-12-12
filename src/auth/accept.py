import json
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.accounts_runtime import AccountsDep
from src.auth.claims import Claims, ServiceClaims, TvClaims, UserClaims
from src.auth.errors import VerificationKeysUnavailableError
from src.auth.scopes import ADMIN_ROLE, ServiceProfile, ServiceScope, profile
from src.logging_ import logger

bearer_scheme = HTTPBearer(
    scheme_name="Bearer",
    auto_error=False,
    description="Gateway API key or local JWT from POST /accounts/v0/dev/internal-token",
)
BearerDep = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)]


@dataclass(frozen=True)
class Auth:
    claims: Claims
    matched: Option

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

    @property
    def via_ai(self) -> bool:
        return isinstance(self.matched, ServiceJWT) and profile(self.matched.scope) == ServiceProfile.AI_TOOLS

    @property
    def via_bot(self) -> bool:
        return isinstance(self.matched, ServiceJWT) and profile(self.matched.scope) == ServiceProfile.BOT

    @property
    def is_admin(self) -> bool:
        return ADMIN_ROLE in self.user.roles

    def has_role(self, emails: Iterable[str]) -> bool:
        if self.via_ai:
            return False
        email = self.user.email.casefold()
        return any(entry.casefold() == email for entry in emails)

    def require_owner(self, uid: str) -> None:
        if isinstance(self.claims, ServiceClaims) and self.claims.act_sub == "all":
            return
        if self.user.uid != uid:
            raise HTTPException(403, "This key is bound to another user")

    def require_owner_email(self, email: str) -> None:
        if isinstance(self.claims, ServiceClaims) and self.claims.act_sub == "all":
            return
        if self.user.email.casefold() != email.casefold():
            raise HTTPException(403, "This key is bound to another user")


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

    async def verify(self, request: Request, bearer: BearerDep, accounts: AccountsDep) -> Auth | None:
        headers = request.headers.getlist("Authorization")
        claims = None
        if len(headers) == 1 and bearer and bearer.credentials:
            try:
                claims = await accounts.verify(bearer.credentials)
            except VerificationKeysUnavailableError as error:
                raise HTTPException(503, "Verification keys unavailable") from error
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
                raise HTTPException(
                    401,
                    "Unable to verify credentials" if headers else "Credentials not provided",
                    headers=None if headers else {"WWW-Authenticate": "Bearer"},
                )
            raise HTTPException(403, "Expected one of: " + ", ".join(map(str, self.options)))
        if claims is None:
            return None
        auth = Auth(claims, matched)
        if auth.via_ai:
            auth.user.roles = [role for role in auth.user.roles if role != ADMIN_ROLE]
        return auth


@cache
def Accept(*options: Option):  # noqa: N802 - matches FastAPI dependency declarations
    # fastapi-derive-responses inspects function source and cannot inspect callable instances.
    return Alternatives(*options).verify
