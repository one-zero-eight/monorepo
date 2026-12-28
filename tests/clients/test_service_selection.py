"""Only service routes and their models belong in generated clients."""

import datetime as dtm
import importlib
import sys
from copy import deepcopy
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI, UploadFile
from httpxgen.generator import GenerationError
from httpxgen.io import write_client
from httpxgen.openapi import OpenAPISpec
from pydantic import BaseModel

from scripts import generate_clients
from scripts.export_openapi import SERVICES
from scripts.generate_clients import client_schema
from scripts.service_openapi import select_service_operations
from src.auth import Accept, Auth, ServiceJWT, UserDep
from src.auth.scopes import ACCOUNTS_ID_PATTERN, INNOHASSLE_USER_ID_HEADER


class Nested(BaseModel):
    date: dtm.date
    security: str


class Profile(BaseModel):
    nested: Nested


class Private(BaseModel):
    secret: str


Bot = ServiceJWT("music-room/bot", act_sub="uid")
AI = ServiceJWT("music-room/ai-tools", act_sub="uid")
S2S = ServiceJWT("music-room/s2s", act_sub="all")


@pytest.fixture
def contract():
    app = FastAPI()

    @app.get("/profile", operation_id="read_profile")
    def profile(auth: Annotated[Auth, Depends(Accept(AI, Bot))]) -> Profile:
        raise AssertionError

    @app.patch("/profile", operation_id="private_write")
    def private_write(auth: UserDep, body: Private) -> Private:
        return body

    @app.get("/s2s/feed/{user_id}", operation_id="feed")
    def feed(user_id: str, target_id: str, auth: Annotated[Auth, Depends(Accept(S2S))]) -> str:
        return user_id

    @app.post("/upload", operation_id="upload")
    def upload(file: UploadFile, auth: Annotated[Auth, Depends(Accept(Bot))]) -> None:
        raise AssertionError

    @app.get("/s2s-other/debug", tags=["S2S"])
    def debug() -> None:
        raise AssertionError

    return select_service_operations("music_room", app)


def test_selects_methods_and_their_models(contract):
    assert {path: set(item) for path, item in contract["paths"].items()} == {
        "/s2s/feed/{user_id}": {"get"},
        "/profile": {"get"},
        "/upload": {"post"},
    }
    assert "Private" not in contract["components"]["schemas"]
    parameters = contract["paths"]["/s2s/feed/{user_id}"]["get"]["parameters"]
    assert {(p["in"], p["name"]) for p in parameters} == {("path", "user_id"), ("query", "target_id")}
    profile = contract["paths"]["/profile"]["get"]
    actor = next(p for p in profile["parameters"] if p["name"] == INNOHASSLE_USER_ID_HEADER)
    assert not actor["required"] and actor["schema"]["pattern"] == f"^{ACCOUNTS_ID_PATTERN}$"


@pytest.mark.parametrize(
    "profiles",
    [
        [],
        None,
        "music-room/bot",
        ["UserJWT"],
        [str(AI), str(AI)],
        ["ServiceJWT(music-room/bot:me, act_sub=uid)"],
        ["ServiceJWT(printers/bot, act_sub=uid)"],
        [str(S2S)],
        ["ServiceJWT(music-room/ai-tools, act_sub=all)"],
    ],
)
def test_generation_rejects_malformed_or_wrong_grants(contract, profiles):
    contract["paths"]["/profile"]["get"]["x-accepts"] = profiles
    with pytest.raises(ValueError):
        client_schema("music_room", contract)


@pytest.mark.parametrize("change", ["missing-policy", "bot", "anonymous", "actor-header"])
def test_s2s_requires_an_explicit_service_policy(contract, change):
    op = contract["paths"]["/s2s/feed/{user_id}"]["get"]
    match change:
        case "missing-policy":
            op.pop("x-accepts")
        case "bot":
            op["x-accepts"] = [str(Bot)]
        case "anonymous":
            op["security"].append({})
        case "actor-header":
            op["parameters"].append({"name": INNOHASSLE_USER_ID_HEADER, "in": "header"})
    with pytest.raises(ValueError):
        client_schema("music_room", contract)


@pytest.mark.parametrize(
    "change",
    [
        "missing-actor",
        "required-actor",
        "bad-actor-schema",
        "missing-security",
        "api-key",
        "wrong-bearer",
        "telegram-for-ai",
        "telegram-bounds",
    ],
)
def test_generation_requires_valid_bearer_and_actor_parameters(contract, change):
    op = contract["paths"]["/profile"]["get"]
    actor, telegram = op["parameters"]
    match change:
        case "missing-actor":
            op.pop("parameters")
        case "required-actor":
            actor["required"] = True
        case "bad-actor-schema":
            actor["schema"] = {"type": "integer"}
        case "missing-security":
            op["security"] = []
        case "api-key":
            op["security"].append({"UnusedKey": []})
        case "wrong-bearer":
            contract["components"]["securitySchemes"]["Bearer"]["scheme"] = "basic"
        case "telegram-for-ai":
            op["x-accepts"] = [str(AI)]
        case "telegram-bounds":
            telegram["schema"]["minimum"] = 0
    with pytest.raises(ValueError):
        client_schema("music_room", contract)


def test_unknown_or_empty_services_do_not_export_the_full_api():
    with pytest.raises(ValueError, match="no operations selected"):
        select_service_operations("music_room", FastAPI())
    with pytest.raises(ValueError, match="Unregistered"):
        generate_clients.load_schema("sport_v3")
    assert set(generate_clients.CLIENTS) == set(SERVICES)


def test_wire_normalization_preserves_literal_data(contract):
    nested = contract["components"]["schemas"]["Nested"]
    literal = {"type": "string", "format": "date"}
    nested["default"] = deepcopy(literal)
    nested["properties"]["default"] = deepcopy(literal)
    normalized = client_schema("music_room", contract).model_dump(mode="json", by_alias=True, exclude_none=True)
    schemas = normalized["components"]["schemas"]
    assert schemas["Nested"]["default"] == literal
    assert schemas["Nested"]["properties"]["default"]["$ref"].endswith("/CalendarDate")
    assert schemas["CalendarDate"]["format"] == "date"
    assert any(model.get("properties", {}).get("file", {}).get("format") == "binary" for model in schemas.values())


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


def test_generation_accepts_mixed_operations_independent_of_path(contract):
    contract["paths"]["/profile"]["get"]["x-accepts"].extend(["UserJWT", str(S2S)])
    contract["paths"]["/feed/{user_id}"] = contract["paths"].pop("/s2s/feed/{user_id}")
    schema = client_schema("music_room", contract)
    assert "/profile" in schema.paths and "/feed/{user_id}" in schema.paths
