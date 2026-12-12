import re

from pydantic import BaseModel, Field

from src.auth.scopes import ACCOUNTS_ID_PATTERN


class UserClaims(BaseModel):
    uid: str
    email: str
    name: str | None = None
    telegram_id: int | None = None
    telegram_username: str | None = None
    roles: list[str] = Field(default_factory=list)


class ServiceClaims(BaseModel):
    sub: str
    client_id: str | None = None
    scope: str
    act_sub: str
    actor: UserClaims | None = None

    @property
    def scopes(self) -> set[str]:
        return set(self.scope.split())


class TvClaims(BaseModel):
    room_id: str = Field(min_length=1)
    client_id: str | None = None


type Claims = UserClaims | ServiceClaims | TvClaims


def parse_claims(payload: dict, audience: str) -> Claims | None:
    if "actor" in payload:
        return None  # The actor is signed as flat fields, never as a nested object.
    match payload.get("typ"):
        case "tv":
            if audience != "room-booking" or {"uid", "sub", "scope", "act_sub"} & payload.keys():
                return None
            return TvClaims.model_validate(payload, strict=True)
        case "user":
            if {"room_id", "scope", "act_sub"} & payload.keys() or payload.get("sub") != payload.get("uid"):
                return None
            user = UserClaims.model_validate(payload, strict=True)
            return user if re.fullmatch(ACCOUNTS_ID_PATTERN, user.uid) else None
        case "service":
            if "room_id" in payload or "uid" in payload:
                return None
            return parse_service_claims(payload, audience)
        case _:
            return None


def parse_service_claims(payload: dict, audience: str) -> ServiceClaims | None:
    service = ServiceClaims.model_validate(payload, strict=True)
    if not service.sub.strip() or re.fullmatch(ACCOUNTS_ID_PATTERN, service.sub, re.IGNORECASE):
        return None
    if not service.scopes or any(not scope.startswith(audience + "/") or ":" in scope for scope in service.scopes):
        return None
    if service.act_sub != "all":
        if not re.fullmatch(ACCOUNTS_ID_PATTERN, service.act_sub):
            return None
        service.actor = UserClaims.model_validate({**payload, "uid": service.act_sub}, strict=True)
    return service
