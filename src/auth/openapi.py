from collections.abc import Iterable, Iterator
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts

from src.auth.accept import Alternatives, NoToken, ServiceJWT, UserJWT
from src.auth.scopes import ACCOUNTS_ID_HEADER, ACCOUNTS_ID_PATTERN, TELEGRAM_ID_HEADER

UNAUTHORIZED = {"description": "Unable to verify credentials OR Credentials not provided"}
FORBIDDEN = {"description": "Access denied, not enough permissions"}


def route_auth(route: RouteContext) -> Alternatives | None:
    pending = [route.dependant]
    policies = set()
    while pending:
        dep = pending.pop()
        policy = getattr(dep.call, "__self__", None)
        if isinstance(policy, Alternatives):
            policies.add(policy)
        pending.extend(dep.dependencies)
    if len(policies) > 1:
        raise ValueError(f"Conflicting Accept dependencies: {route.path}")
    return next(iter(policies), None)


def protected_routes(app: FastAPI) -> Iterator[tuple[RouteContext, Alternatives]]:
    for route in iter_route_contexts(app.routes):
        if not isinstance(route.original_route, APIRoute) or not route.path:
            continue
        policy = route_auth(route)
        s2s = route.path.startswith("/s2s/")
        if policy is None:
            if s2s:
                raise ValueError(f"Missing S2S policy: {route.path}")
            continue
        for option in policy.options:
            if s2s != (isinstance(option, ServiceJWT) and option.scope.endswith("/s2s")):
                raise ValueError(f"S2S policy and route namespace disagree: {route.path}")
        yield route, policy


def validate_routes(app: FastAPI, service: str) -> None:
    for route, policy in protected_routes(app):
        for option in policy.options:
            if isinstance(option, ServiceJWT) and not option.scope.startswith(service + "/"):
                raise ValueError(f"Wrong audience on {route.path}: {option.scope}")


def apply_service_openapi(
    routes: Iterable[tuple[RouteContext, Alternatives]], schema: dict[str, Any], production: bool
) -> None:
    for route, policy in routes:
        if not route.include_in_schema:
            continue
        services = [o for o in policy.options if isinstance(o, ServiceJWT)]
        headers = []
        if any(o.scope.endswith(("/ai-tools", "/bot")) for o in services):
            headers.append((ACCOUNTS_ID_HEADER, {"type": "string", "pattern": f"^{ACCOUNTS_ID_PATTERN}$"}))
        if any(o.scope.endswith("/bot") for o in services):
            headers.append((TELEGRAM_ID_HEADER, {"type": "integer", "minimum": 1, "maximum": 2**63 - 1}))
        for method in route.methods or ():
            operation = schema["paths"][route.path_format][method.lower()]
            operation["x-accepts"] = list(map(str, policy.options))
            responses = operation.setdefault("responses", {})
            responses.setdefault("401", {"description": "Missing or invalid credential"})
            responses.setdefault("403", {"description": "Operation not permitted"})
            responses.setdefault("503", {"description": "Verification keys unavailable"})
            security = []
            if production and UserJWT() in policy.options:
                schema["components"]["securitySchemes"]["Session"] = {
                    "type": "apiKey",
                    "in": "cookie",
                    "name": "__Host-inh-session",
                }
                security.append({"Session": []})
            if any(not isinstance(o, NoToken) and not (production and isinstance(o, UserJWT)) for o in policy.options):
                security.append({"Bearer": []})
            if NoToken() in policy.options:
                security.append({})
            operation["security"] = security
            for name, spec in headers:
                operation.setdefault("parameters", []).append(
                    {
                        "name": name,
                        "in": "header",
                        "required": False,
                        "schema": spec,
                        "description": "Gateway only. Omit with internal JWTs.",
                    }
                )


def configure_service_openapi(app: FastAPI, *, production: bool = False) -> None:
    original = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            schema = original()
            apply_service_openapi(protected_routes(app), schema, production)
            return schema
        return app.openapi_schema

    app.openapi = openapi  # ty: ignore[invalid-assignment]
