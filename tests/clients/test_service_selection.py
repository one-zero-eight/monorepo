"""Operation/metadata selection, reachable schemas and actual generate/check contracts."""

import datetime as dtm
import importlib
import sys
from copy import deepcopy

import pytest
from httpxgen.generator import GenerationError
from httpxgen.io import write_client
from httpxgen.openapi import OpenAPISpec

from scripts import generate_clients
from scripts.export_openapi import SERVICES
from scripts.generate_clients import client_schema
from scripts.service_openapi import select_service_operations
from src.auth.scopes import ACCOUNTS_ID_HEADER, ACCOUNTS_ID_PATTERN


@pytest.fixture
def contract():
    def operation(name, profiles, mode="on-behalf"):
        return {
            "operationId": name,
            "tags": ["Not an authorization flag"],
            "x-accepts": [f"ServiceJWT({scope}, act_sub={'all' if mode == 's2s' else 'uid'})" for scope in profiles],
            "security": [{"Bearer": []}],
            "responses": {"200": {"$ref": "#/components/responses/Success"}},
        }

    return {
        "openapi": "3.1.0",
        "info": {"title": "Fixture", "version": "1"},
        "paths": {
            "/s2s/feed/{user_id}": {
                "parameters": [{"$ref": "#/components/parameters/Target"}],
                "get": operation("feed", ["music-room/s2s"], "s2s"),
            },
            "/profile": {
                "parameters": [{"$ref": "#/components/parameters/Actor"}],
                "get": operation("read_profile", ["music-room/ai-tools", "music-room/bot"]),
                "patch": {"operationId": "private_write", "responses": {"200": {"description": "Not selected"}}},
            },
            "/upload": {
                "parameters": [{"$ref": "#/components/parameters/Actor"}],
                "post": {
                    **operation("upload", ["music-room/bot"]),
                    "requestBody": {"$ref": "#/components/requestBodies/Upload"},
                },
            },
            "/s2s-other/debug": {
                "get": {
                    "operationId": "debug",
                    "tags": ["Schedule Integration", "Clubs"],
                    "security": [{"Bearer": []}],
                    "responses": {"200": {"description": "Not selected"}},
                }
            },
        },
        "webhooks": {
            "private": {
                "post": {
                    "requestBody": {
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Private"}}}
                    },
                    "responses": {"200": {"description": "Not selected"}},
                }
            }
        },
        "components": {
            "securitySchemes": {
                "Bearer": {"type": "http", "scheme": "bearer"},
                "UnusedKey": {"type": "apiKey", "in": "header", "name": "x-key"},
            },
            "parameters": {
                "Actor": {
                    "name": ACCOUNTS_ID_HEADER,
                    "in": "header",
                    "required": False,
                    "schema": {"$ref": "#/components/schemas/AccountsId"},
                },
                "Target": {"name": "user_id", "in": "path", "required": True, "schema": {"type": "integer"}},
                "Unused": {"name": "private", "in": "query", "schema": {"type": "string"}},
            },
            "responses": {
                "Success": {
                    "description": "Profile",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Profile"}}},
                    "headers": {"X-Trace": {"$ref": "#/components/headers/Trace"}},
                }
            },
            "headers": {"Trace": {"schema": {"$ref": "#/components/schemas/TraceId"}}},
            "requestBodies": {
                "Upload": {
                    "required": True,
                    "content": {"multipart/form-data": {"schema": {"$ref": "#/components/schemas/Upload"}}},
                }
            },
            "schemas": {
                "AccountsId": {"type": "string", "pattern": f"^{ACCOUNTS_ID_PATTERN}$"},
                "Profile": {
                    "type": "object",
                    "required": ["nested"],
                    "properties": {"nested": {"$ref": "#/components/schemas/Nested"}},
                },
                "Nested": {
                    "type": "object",
                    "required": ["date", "security"],
                    "properties": {
                        "date": {"type": "string", "format": "date"},
                        "security": {"type": "string"},
                        "child": {"$ref": "#/components/schemas/Recursive"},
                    },
                },
                "Recursive": {"type": "object", "properties": {"next": {"$ref": "#/components/schemas/Recursive"}}},
                "TraceId": {"type": "string"},
                "Upload": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {"file": {"type": "string", "contentMediaType": "application/octet-stream"}},
                },
                "Private": {"type": "object", "properties": {"secret": {"type": "string"}}},
                "UnreachableBroken": {"$ref": "#/components/schemas/Absent"},
            },
        },
    }


def test_selects_methods_not_tags_similar_paths_or_full_bot_apis(contract):
    original = deepcopy(contract)
    selected = select_service_operations("music_room", contract)
    assert {path: set(item) & {"get", "post", "patch"} for path, item in selected["paths"].items()} == {
        "/s2s/feed/{user_id}": {"get"},
        "/profile": {"get"},
        "/upload": {"post"},
    }
    assert "webhooks" not in selected
    assert (
        selected["paths"]["/s2s/feed/{user_id}"]["parameters"] == original["paths"]["/s2s/feed/{user_id}"]["parameters"]
    )
    assert contract == original


def test_retains_transitive_dto_parameter_response_request_body_header_and_security_refs(contract):
    components = select_service_operations("music_room", contract)["components"]
    assert set(components["schemas"]) == {"AccountsId", "Profile", "Nested", "Recursive", "TraceId", "Upload"}
    assert set(components["parameters"]) == {"Actor", "Target"}
    assert set(components["responses"]) == {"Success"}
    assert set(components["requestBodies"]) == {"Upload"}
    assert set(components["headers"]) == {"Trace"}
    assert set(components["securitySchemes"]) == {"Bearer"}


@pytest.mark.parametrize(
    "profiles",
    [
        [],
        None,
        "music-room/bot",
        ["music-room"],
        ["music-room/bot:me"],
        ["music-room/bot:*"],
        ["music-room/bot", "music-room/bot"],
        ["music-room/unknown"],
        ["printers/bot"],
        ["music-room/s2s"],
    ],
)
def test_rejects_malformed_unknown_bound_wrong_receiver_or_ordinary_s2s_metadata(contract, profiles):
    contract["paths"]["/profile"]["get"]["x-accepts"] = (
        [f"ServiceJWT({scope}, act_sub=uid)" for scope in profiles] if isinstance(profiles, list) else profiles
    )
    with pytest.raises(ValueError):
        select_service_operations("music_room", contract)


@pytest.mark.parametrize("change", ["missing-policy", "wrong-mode", "bot-policy", "anonymous", "actor-header"])
def test_s2s_requires_exact_service_only_runtime_policy(contract, change):
    path_item = contract["paths"]["/s2s/feed/{user_id}"]
    operation = path_item["get"]
    if change == "missing-policy":
        operation.pop("x-accepts")
    elif change == "wrong-mode":
        operation["x-accepts"].append("UserJWT")
    elif change == "bot-policy":
        operation["x-accepts"] = ["ServiceJWT(music-room/bot, act_sub=uid)"]
    elif change == "anonymous":
        operation["security"].append({})
    else:
        path_item["parameters"].append({"$ref": "#/components/parameters/Actor"})
    with pytest.raises(ValueError):
        select_service_operations("music_room", contract)


@pytest.mark.parametrize(
    "change",
    [
        "missing-mode",
        "missing-actor",
        "required-actor",
        "bad-actor-schema",
        "missing-security",
        "api-key",
        "wrong-bearer",
        "telegram-for-ai",
    ],
)
def test_incomplete_on_behalf_policy_is_an_error_not_an_inclusion_fallback(contract, change):
    operation = contract["paths"]["/profile"]["get"]
    if change == "missing-mode":
        operation["x-accepts"] = ["ServiceJWT(music-room/bot, act_sub=all)"]
    elif change == "missing-actor":
        contract["paths"]["/profile"].pop("parameters")
    elif change == "required-actor":
        contract["components"]["parameters"]["Actor"]["required"] = True
    elif change == "bad-actor-schema":
        contract["components"]["schemas"]["AccountsId"] = {"type": "integer"}
    elif change == "missing-security":
        operation["security"] = []
    elif change == "api-key":
        operation["security"].append({"UnusedKey": []})
    elif change == "wrong-bearer":
        contract["components"]["securitySchemes"]["Bearer"]["scheme"] = "basic"
    else:
        operation["x-accepts"] = ["ServiceJWT(music-room/ai-tools, act_sub=uid)"]
        operation["parameters"] = [{"name": "X-Telegram-User-Id", "in": "header", "schema": {"type": "integer"}}]
    with pytest.raises(ValueError):
        select_service_operations("music_room", contract)


def test_typed_s2s_actor_query_and_shared_security_remain_reachable(contract):
    item = contract["paths"]["/s2s/feed/{user_id}"]
    actor = {
        "name": "actor_user_id",
        "in": "query",
        "required": True,
        "schema": {"$ref": "#/components/schemas/AccountsId"},
    }
    item["get"]["parameters"] = [actor]
    contract["components"]["securitySchemes"]["BaseBearer"] = contract["components"]["securitySchemes"]["Bearer"]
    contract["components"]["securitySchemes"]["Bearer"] = {"$ref": "#/components/securitySchemes/BaseBearer"}
    selected = select_service_operations("music_room", contract)
    assert selected["paths"]["/s2s/feed/{user_id}"]["get"]["parameters"] == [actor]
    assert set(selected["components"]["securitySchemes"]) == {"Bearer", "BaseBearer"}


@pytest.mark.parametrize("reference", ["#/components/schemas/Missing", "https://outside.test/schema.json#/Private"])
def test_missing_or_external_reachable_refs_are_errors(contract, reference):
    contract["components"]["schemas"]["Profile"]["properties"]["nested"]["$ref"] = reference
    with pytest.raises(ValueError, match="reference"):
        select_service_operations("music_room", contract)


def test_bot_telegram_alternative_is_typed_bounded_and_not_a_required_actor(contract):
    telegram = {
        "name": "X-Telegram-User-Id",
        "in": "header",
        "required": False,
        "schema": {"type": "integer", "minimum": 1, "maximum": 2**63 - 1},
    }
    contract["paths"]["/profile"]["get"]["parameters"] = [telegram]
    selected = select_service_operations("music_room", contract)
    assert selected["paths"]["/profile"]["get"]["parameters"] == [telegram]
    telegram["required"] = True
    with pytest.raises(ValueError, match="bounded integer"):
        select_service_operations("music_room", contract)


def test_root_bearer_inheritance_and_nested_pointer_refs_are_retained(contract):
    contract["security"] = [{"Bearer": []}]
    for item in contract["paths"].values():
        for method, operation in item.items():
            if method in {"get", "post"}:
                operation.pop("security", None)
    contract["components"]["schemas"]["Choice"] = {"oneOf": [{"$ref": "#/components/schemas/Nested"}]}
    contract["components"]["schemas"]["Profile"]["properties"]["nested"]["$ref"] = "#/components/schemas/Choice/oneOf/0"
    selected = select_service_operations("music_room", contract)
    assert selected["security"] == [{"Bearer": []}]
    assert "Choice" in selected["components"]["schemas"]
    assert "Nested" in selected["components"]["schemas"]


def test_discriminator_mapping_is_transitively_reachable(contract):
    contract["components"]["schemas"]["Nested"]["discriminator"] = {
        "propertyName": "kind",
        "mapping": {"example": "#/components/schemas/Tagged"},
    }
    contract["components"]["schemas"]["Tagged"] = {"type": "object"}
    assert "Tagged" in select_service_operations("music_room", contract)["components"]["schemas"]


def test_unknown_or_empty_services_do_not_use_a_full_schema_fallback(contract):
    contract["paths"] = {"/only-user": {"get": {"responses": {"200": {"description": "User only"}}}}}
    with pytest.raises(ValueError, match="no operations selected"):
        select_service_operations("music_room", contract)
    with pytest.raises(ValueError):
        select_service_operations("sport_v3", contract)
    with pytest.raises(ValueError, match="Unregistered"):
        generate_clients.load_schema("sport_v3")
    assert set(generate_clients.CLIENTS) == set(SERVICES)
    assert "sport_v3" not in generate_clients.CLIENTS
    assert {"schedule", "maps", "when2meet"} <= set(SERVICES)


def test_reference_traversal_and_wire_normalization_preserve_literal_payloads_and_reserved_property_names(contract):
    nested = contract["components"]["schemas"]["Nested"]
    nested["properties"]["$ref"] = {"type": "string"}
    nested["properties"]["default"] = {"type": "string", "format": "date"}
    literal = {"type": "string", "format": "date", "$ref": "opaque literal, not a component reference"}
    nested["default"] = literal
    nested["examples"] = [literal]
    content = contract["components"]["responses"]["Success"]["content"]["application/json"]
    content["examples"] = {"default": {"$ref": "#/components/examples/Seed"}}
    contract["components"]["examples"] = {"Seed": {"value": literal}}
    selected = select_service_operations("music_room", contract)
    assert selected["components"]["examples"]["Seed"]["value"] == literal
    normalized = client_schema("music_room", contract).model_dump(mode="json", by_alias=True, exclude_none=True)
    assert normalized["components"]["schemas"]["Nested"]["default"] == literal
    assert normalized["components"]["schemas"]["Nested"]["examples"] == [literal]
    assert normalized["components"]["schemas"]["Nested"]["properties"]["default"]["$ref"].endswith("/CalendarDate")


def test_wire_normalization_does_not_change_operation_selection(contract):
    normalized = client_schema("music_room", contract).model_dump(mode="json", by_alias=True, exclude_none=True)
    assert set(normalized["paths"]) == {"/profile", "/upload", "/s2s/feed/{user_id}"}
    assert normalized["components"]["schemas"]["CalendarDate"]["format"] == "date"
    assert normalized["components"]["schemas"]["Nested"]["properties"]["date"]["$ref"].endswith("/CalendarDate")
    assert normalized["components"]["schemas"]["Upload"]["properties"]["file"]["format"] == "binary"


def test_real_generation_import_and_check_detect_extra_methods(contract, tmp_path, monkeypatch):
    package = tmp_path / "selection_client"

    def render(schema: OpenAPISpec, *, check: bool = False) -> None:
        write_client(
            spec=schema,
            package_dir=package,
            package_name="selection_client",
            client_name="SelectionClient",
            http_client="httpx",
            check=check,
        )

    selected = client_schema("music_room", contract)
    render(selected)
    render(selected, check=True)
    monkeypatch.syspath_prepend(str(tmp_path))
    module = importlib.import_module("selection_client")
    models = importlib.import_module("selection_client.models")
    assert hasattr(module.SelectionClient, "read_profile")
    assert not hasattr(module.SelectionClient, "private_write")
    assert not hasattr(models, "Private")
    assert models.Nested(date=dtm.date(2026, 12, 1), security="ordinary DTO data").date == dtm.date(2026, 12, 1)
    expanded = deepcopy(contract)
    expanded["paths"]["/profile"]["patch"] = {**expanded["paths"]["/profile"]["get"], "operationId": "extra_method"}
    render(client_schema("music_room", expanded))
    with pytest.raises(GenerationError, match="stale"):
        render(selected, check=True)


def test_default_explicit_service_generate_and_check_use_identical_selection(contract, tmp_path, monkeypatch):
    monkeypatch.setattr(generate_clients, "ROOT", tmp_path)
    monkeypatch.setattr(generate_clients, "CLIENTS", {"music_room": "MusicRoomClient"})
    monkeypatch.setattr(generate_clients, "load_schema", lambda _: deepcopy(contract))
    for options in ([], ["--service", "music_room"], ["--check"], ["--check", "--service", "music_room"]):
        monkeypatch.setattr(sys, "argv", ["generate_clients", *options])
        generate_clients.main()
    generated = (tmp_path / "src/clients/music_room/client.py").read_text(encoding="utf-8")
    assert "private_write" not in generated
    assert "read_profile" in generated
