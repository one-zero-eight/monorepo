"""Strict backend-client operation selection from exported runtime auth policies.

No tag/path allowlists or full-API exceptions. S2S namespace and on-behalf
metadata must agree with the closed runtime registry. Only selected operations
and their transitively reachable components survive.
"""

import re
from collections.abc import Iterator
from copy import deepcopy
from enum import StrEnum
from typing import Any
from urllib.parse import unquote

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


HTTP_METHODS = frozenset({"get", "put", "post", "delete", "options", "head", "patch", "trace"})
# Named object maps are not themselves reference/schema objects. JSON payload
# examples/defaults are data, even when they happen to contain a "$ref" key.
_OBJECT_MAPS = frozenset(
    {
        "properties",
        "patternProperties",
        "$defs",
        "definitions",
        "dependentSchemas",
        "schemas",
        "parameters",
        "requestBodies",
        "responses",
        "headers",
        "securitySchemes",
        "callbacks",
        "pathItems",
        "examples",
        "links",
        "encoding",
        "content",
    }
)
_LITERAL_VALUES = frozenset({"example", "default", "const", "enum", "value"})


def openapi_children(value: dict[str, Any]) -> Iterator[Any]:
    for key, child in value.items():
        if key in _LITERAL_VALUES or (key == "examples" and isinstance(child, list)):
            continue
        if key in _OBJECT_MAPS and isinstance(child, dict):
            yield from child.values()
        else:
            yield child


def resolve_component(spec: dict[str, Any], reference: str) -> tuple[str, str, Any]:
    if not isinstance(reference, str):
        raise TypeError("OpenAPI references must be strings")
    if not reference.startswith("#/components/"):
        raise ValueError(f"Only local component references are supported: {reference}")
    parts = [part.replace("~1", "/").replace("~0", "~") for part in unquote(reference[2:]).split("/")]
    if len(parts) < 3:
        raise ValueError(f"Invalid component reference: {reference}")
    value: Any = spec
    try:
        for part in parts:
            value = value[int(part)] if isinstance(value, list) else value[part]
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise ValueError(f"Unresolved component reference: {reference}") from error
    return parts[1], parts[2], value


def dereference(spec: dict[str, Any], value: dict[str, Any]) -> dict[str, Any]:
    seen: set[str] = set()
    while "$ref" in value:
        reference = value["$ref"]
        if reference in seen:
            raise ValueError(f"Cyclic reference where an object is required: {reference}")
        seen.add(reference)
        _, _, resolved = resolve_component(spec, reference)
        if not isinstance(resolved, dict):
            raise TypeError(f"Expected a referenced object: {reference}")
        value = {**resolved, **{key: child for key, child in value.items() if key != "$ref"}}
    return value


def _security_references(value: Any) -> set[str]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError("Invalid OpenAPI security requirements")
    return {
        f"#/components/securitySchemes/{name.replace('~', '~0').replace('/', '~1')}"
        for requirement in value
        for name in requirement
    }


def component_references(value: Any) -> set[str]:
    references: set[str] = set()
    if isinstance(value, dict):
        if "$ref" in value:
            references.add(value["$ref"])
        discriminator = value.get("discriminator")
        if isinstance(discriminator, dict):
            references.update(discriminator.get("mapping", {}).values())
        for child in openapi_children(value):
            references.update(component_references(child))
    elif isinstance(value, list):
        for child in value:
            references.update(component_references(child))
    return references


def _path_security_references(paths: dict[str, Any]) -> set[str]:
    references: set[str] = set()
    for path_item in paths.values():
        for method, operation in path_item.items():
            if method not in HTTP_METHODS:
                continue
            if "security" in operation:
                references.update(_security_references(operation["security"]))
            for callback in operation.get("callbacks", {}).values():
                if "$ref" not in callback:
                    references.update(_path_security_references(callback))
    return references


def retain_reachable_components(spec: dict[str, Any]) -> dict[str, Any]:
    result = {key: deepcopy(value) for key, value in spec.items() if key != "components"}
    components = spec.get("components", {})
    pending = list(component_references(result) | _path_security_references(result.get("paths", {})))
    if "security" in result:
        pending.extend(_security_references(result["security"]))
    visited: set[str] = set()
    reachable: set[tuple[str, str]] = set()
    while pending:
        reference = pending.pop()
        if reference in visited:
            continue
        visited.add(reference)
        section, name, _ = resolve_component(spec, reference)
        root = components[section][name]
        if (section, name) not in reachable:
            reachable.add((section, name))
            pending.extend(component_references(root))
            if section == "callbacks":
                pending.extend(_path_security_references(root))
            elif section == "pathItems":
                pending.extend(_path_security_references({name: root}))
    retained = {
        section: {name: deepcopy(value) for name, value in entries.items() if (section, name) in reachable}
        for section, entries in components.items()
    }
    result["components"] = {section: entries for section, entries in retained.items() if entries}
    return result


def _parameters(spec: dict[str, Any], path_item: dict[str, Any], operation: dict[str, Any]) -> list[dict[str, Any]]:
    combined: dict[tuple[str, str], dict[str, Any]] = {}
    for value in [*path_item.get("parameters", []), *operation.get("parameters", [])]:
        parameter = dereference(spec, value)
        key = (parameter["in"], parameter["name"].lower() if parameter["in"] == "header" else parameter["name"])
        combined[key] = parameter
    return list(combined.values())


def _verify_operation(
    service: Service, path: str, path_item: dict[str, Any], operation: dict[str, Any], spec: dict[str, Any]
) -> bool:
    is_s2s = path.startswith("/s2s/")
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
        if not is_s2s and item in ("UserJWT", "NoToken", "TvJWT"):
            continue
        match = re.fullmatch(r"ServiceJWT\(([^,]+), act_sub=(all|uid)\)", item)
        if not match:
            raise ValueError(f"Unknown authentication alternative: {item}")
        scope = ServiceScope(match[1])
        if not scope.startswith(service + "/") or is_s2s != scope.endswith("/s2s"):
            raise ValueError(f"Service policy mismatch: {path}")
        if scope == ServiceScope.SCHEDULE_IMPORT:
            continue  # The standalone parser does not use a domain client.
        if not is_s2s and match[2] != "uid":
            raise ValueError(f"Missing actor: {path}")
        grants.add(scope)
    if not grants:
        if is_s2s:
            raise ValueError(f"Missing runtime service policy: {path}")
        return False
    kinds = {ServiceProfile(profile.partition("/")[2]) for profile in grants}
    security = operation.get("security", spec.get("security", []))
    if not security or not any(requirement == {"Bearer": []} for requirement in security):
        raise ValueError(f"Service operation requires Bearer security: {path}")
    if is_s2s and {} in security:
        raise ValueError(f"S2S cannot allow anonymous security: {path}")
    if any(requirement not in ({}, {"Bearer": []}) for requirement in security):
        raise ValueError(f"Unexpected service security alternative: {path}")
    bearer = dereference(spec, spec.get("components", {}).get("securitySchemes", {}).get("Bearer", {}))
    if bearer.get("type") != "http" or bearer.get("scheme", "").lower() != "bearer":
        raise ValueError(f"Missing HTTP Bearer security scheme: {path}")
    parameters = _parameters(spec, path_item, operation)
    headers = {parameter["name"].lower(): parameter for parameter in parameters if parameter["in"] == "header"}
    actor = headers.get(ACCOUNTS_ID_HEADER.lower())
    telegram = headers.get(TELEGRAM_ID_HEADER.lower())
    if is_s2s:
        if actor is not None or telegram is not None:
            raise ValueError(f"S2S uses typed actor/target parameters, not identity headers: {path}")
    else:
        if actor is None or actor.get("required", False):
            raise ValueError(f"On-behalf operation requires an optional Accounts identity header: {path}")
        actor_schema = dereference(spec, actor.get("schema", {}))
        if actor_schema.get("type") != "string" or actor_schema.get("pattern") != f"^{ACCOUNTS_ID_PATTERN}$":
            raise ValueError(f"On-behalf identity must use the canonical Accounts ID schema: {path}")
        if telegram is not None:
            if ServiceProfile.BOT not in kinds:
                raise ValueError(f"Telegram identity without a bot profile: {path}")
            telegram_schema = dereference(spec, telegram.get("schema", {}))
            if (
                telegram.get("required", False)
                or telegram_schema.get("type") != "integer"
                or telegram_schema.get("minimum") != 1
                or telegram_schema.get("maximum") != 2**63 - 1
            ):
                raise ValueError(f"Telegram identity must be an optional bounded integer header: {path}")
    return True


def select_service_operations(service: str, spec: dict[str, Any]) -> dict[str, Any]:
    receiver = Service(service.replace("_", "-"))
    selected: dict[str, Any] = {}
    for path, path_item in spec.get("paths", {}).items():
        if "$ref" in path_item or "x-accepts" in path_item:
            raise ValueError(f"Service policy must be declared per operation: {path}")
        methods = {
            method: deepcopy(operation)
            for method, operation in path_item.items()
            if method in HTTP_METHODS and _verify_operation(receiver, path, path_item, operation, spec)
        }
        if methods:
            selected[path] = {key: deepcopy(value) for key, value in path_item.items() if key not in HTTP_METHODS}
            selected[path].update(methods)
    if not selected:
        raise ValueError(f"{service}: no operations selected; declare real S2S or on-behalf runtime policies")
    result = {key: value for key, value in spec.items() if key != "webhooks"}
    result["paths"] = selected
    if all(
        "security" in operation
        for item in selected.values()
        for method, operation in item.items()
        if method in HTTP_METHODS
    ):
        result.pop("security", None)
    return retain_reachable_components(result)
