"""Export only the FastAPI routes callable by another service."""

import re
from enum import StrEnum
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from src.auth import ServiceJWT
from src.auth.openapi import apply_service_openapi, protected_routes, validate_routes
from src.auth.scopes import (
    ACCOUNTS_ID_HEADER,
    ACCOUNTS_ID_PATTERN,
    TELEGRAM_ID_HEADER,
    ServiceScope,
)


class Service(StrEnum):
    SCHEDULE = "schedule"
    SCHEDULE_ASSISTANT = "schedule-assistant"
    ROOM_BOOKING = "room-booking"
    EVENTS = "events"
    CLUBS = "clubs"
    MAPS = "maps"
    MUSIC_ROOM = "music-room"
    MUSIC_ROOM_BOT = "music-room-bot"
    PRINTERS = "printers"
    WHEN2MEET = "when2meet"


class ServiceProfile(StrEnum):
    S2S = "s2s"
    BOT = "bot"
    AI_TOOLS = "ai-tools"
    BOOK_FOR_USER = "book-for-user"


def select_service_operations(service: str, app: FastAPI) -> dict[str, Any]:
    receiver = Service(service.replace("_", "-"))
    validate_routes(app, receiver)
    selected = [
        (route, policy)
        for route, policy in protected_routes(app)
        if route.include_in_schema
        and any(
            isinstance(option, ServiceJWT) and option.scope != ServiceScope.SCHEDULE_IMPORT for option in policy.options
        )
    ]
    if not selected:
        raise ValueError(f"{service}: no operations selected")
    schema = get_openapi(
        title=app.title,
        version=app.version,
        routes=[route for route, _ in selected],
        separate_input_output_schemas=app.separate_input_output_schemas,
    )
    apply_service_openapi(selected, schema, production=False)
    return schema


def verify_operation(service: Service, path: str, operation: dict[str, Any], spec: dict[str, Any]) -> None:
    options = operation.get("x-accepts", [])
    if options == [] and "x-accepts" in operation:
        raise ValueError(f"Empty x-accepts: {path}")
    if (
        not isinstance(options, list)
        or not all(isinstance(item, str) for item in options)
        or len(set(options)) != len(options)
    ):
        raise ValueError(f"Invalid x-accepts: {path}")
    grants = set()
    for item in options:
        if item in ("UserJWT", "NoToken", "TvJWT"):
            continue
        match = re.fullmatch(r"ServiceJWT\(([^,]+), act_sub=(all|uid)\)", item)
        if not match:
            raise ValueError(f"Unknown authentication alternative: {item}")
        scope = ServiceScope(match[1])
        if not scope.startswith(service + "/"):
            raise ValueError(f"Service policy mismatch: {path}")
        if scope == ServiceScope.SCHEDULE_IMPORT:
            continue  # The standalone parser does not use a domain client.
        if not scope.endswith("/s2s") and match[2] != "uid":
            raise ValueError(f"Missing actor: {path}")
        grants.add(scope)
    if not grants:
        raise ValueError(f"Missing runtime service policy: {path}")
    kinds = {ServiceProfile(profile.partition("/")[2]) for profile in grants}
    security = operation.get("security", spec.get("security", []))
    if not security or not any(requirement == {"Bearer": []} for requirement in security):
        raise ValueError(f"Service operation requires Bearer security: {path}")
    if ({} in security) != ("NoToken" in options):
        raise ValueError(f"Anonymous security must match NoToken: {path}")
    if any(requirement not in ({}, {"Bearer": []}) for requirement in security):
        raise ValueError(f"Unexpected service security alternative: {path}")
    bearer = spec.get("components", {}).get("securitySchemes", {}).get("Bearer", {})
    if bearer.get("type") != "http" or bearer.get("scheme", "").lower() != "bearer":
        raise ValueError(f"Missing HTTP Bearer security scheme: {path}")
    parameters = operation.get("parameters", [])
    headers = {parameter["name"].lower(): parameter for parameter in parameters if parameter["in"] == "header"}
    actor = headers.get(ACCOUNTS_ID_HEADER.lower())
    telegram = headers.get(TELEGRAM_ID_HEADER.lower())
    if kinds == {ServiceProfile.S2S}:
        if actor is not None or telegram is not None:
            raise ValueError(f"Actorless service operations do not accept identity headers: {path}")
    else:
        if actor is None or actor.get("required", False):
            raise ValueError(f"On-behalf operation requires an optional Accounts identity header: {path}")
        actor_schema = actor.get("schema", {})
        if actor_schema.get("type") != "string" or actor_schema.get("pattern") != f"^{ACCOUNTS_ID_PATTERN}$":
            raise ValueError(f"On-behalf identity must use the canonical Accounts ID schema: {path}")
        if ServiceProfile.BOT in kinds and telegram is None:
            raise ValueError(f"Missing Telegram identity header: {path}")
        if telegram is not None:
            if ServiceProfile.BOT not in kinds:
                raise ValueError(f"Telegram identity without a bot profile: {path}")
            telegram_schema = telegram.get("schema", {})
            if (
                telegram.get("required", False)
                or telegram_schema.get("type") != "integer"
                or telegram_schema.get("minimum") != 1
                or telegram_schema.get("maximum") != 2**63 - 1
            ):
                raise ValueError(f"Telegram identity must be an optional bounded integer header: {path}")
