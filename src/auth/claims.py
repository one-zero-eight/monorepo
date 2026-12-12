import re
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, Field, TypeAdapter

from src.auth.scopes import ACCOUNTS_ID_PATTERN, ADMIN_ROLE, ServiceProfile, profile


class TokenType(StrEnum):
    USER = "user"
    SERVICE = "service"
    TV = "tv"


class UserClaims(BaseModel):
    typ: Literal[TokenType.USER] = TokenType.USER
    uid: str
    email: str
    name: str | None = None
    telegram_id: int | None = None
    telegram_username: str | None = None
    roles: list[str] = Field(default_factory=list)


class ServiceClaims(BaseModel):
    typ: Literal[TokenType.SERVICE] = TokenType.SERVICE
    sub: str
    client_id: str | None = None
    scope: str
    act_sub: str
    actor: UserClaims | None = None

    @property
    def scopes(self) -> set[str]:
        return set(self.scope.split())

    def has_profile(self, kind: ServiceProfile) -> bool:
        return any(profile(scope) == kind for scope in self.scopes)


class TvClaims(BaseModel):
    typ: Literal[TokenType.TV] = TokenType.TV
    room_id: str = Field(min_length=1)
    client_id: str | None = None


type Claims = UserClaims | ServiceClaims | TvClaims
_claims = TypeAdapter(Annotated[Claims, Field(discriminator="typ")])
_actor_fields = UserClaims.model_fields.keys() - {"uid", "typ"}


def parse_claims(payload: dict, audience: str) -> Claims | None:
    # The SDK already checked the JWT envelope. Accounts signs only flat actor fields.
    data = {k: v for k, v in payload.items() if k not in {"iss", "aud", "iat", "exp"}}
    if "actor" in data:
        return None
    if data.get("typ") == TokenType.USER:
        if data.pop("sub", None) != data.get("uid"):
            return None
    elif data.get("typ") == TokenType.SERVICE and data.get("act_sub") != "all":
        actor = {key: data.pop(key) for key in _actor_fields if key in data}
        data["actor"] = {"uid": data.get("act_sub"), **actor}

    claims = _claims.validate_python(data, strict=True, extra="forbid")
    if isinstance(claims, TvClaims):
        return claims if audience == "room-booking" else None
    if isinstance(claims, ServiceClaims):
        if not claims.sub.strip() or re.fullmatch(ACCOUNTS_ID_PATTERN, claims.sub, re.IGNORECASE):
            return None
        if not claims.scopes or any(not scope.startswith(audience + "/") or ":" in scope for scope in claims.scopes):
            return None
        if claims.actor and claims.has_profile(ServiceProfile.AI_TOOLS):
            claims.actor.roles = [role for role in claims.actor.roles if role != ADMIN_ROLE]
        user = claims.actor
    else:
        user = claims
    return claims if user is None or re.fullmatch(ACCOUNTS_ID_PATTERN, user.uid) else None
