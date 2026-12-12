import json
from typing import Annotated

import pytest
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserJWT
from src.auth.errors import VerificationKeysUnavailableError
from src.auth.openapi import configure_service_openapi, validate_routes
from src.inh_accounts_sdk import InNoHassleAccounts

UID = "507f1f77bcf86cd799439011"
Other = "507f1f77bcf86cd799439012"
User = UserJWT()
Bot = ServiceJWT("music-room/bot", act_sub="uid")
AI = ServiceJWT("music-room/ai-tools", act_sub="uid")
S2S = ServiceJWT("music-room/s2s", act_sub="all")
OwnerBound = ServiceJWT("music-room/s2s", act_sub="uid")


@pytest.fixture
def app(internal_signing_key):
    api = FastAPI()
    sdk = InNoHassleAccounts(service_name="music-room", environment="testing")
    sdk.key_set = {"keys": [internal_signing_key.as_dict(private=False)]}
    api.state.inh_accounts = sdk

    def actor(auth: Annotated[Auth | None, Depends(Accept(User, Bot, AI, NoToken()))]):
        return auth.user.uid if auth else None

    @api.get("/profile")
    def profile(uid: Annotated[str | None, Depends(actor)]):
        return uid

    router = APIRouter()

    @router.get("/all")
    def all_users(auth: Annotated[Auth, Depends(Accept(S2S))]):
        return auth.caller

    @router.get("/own/{email}")
    def own(email: str, auth: Annotated[Auth, Depends(Accept(S2S, OwnerBound))]):
        auth.require_owner_email(email)
        return email

    api.include_router(router, prefix="/s2s")
    validate_routes(api, "music-room")
    return api


@pytest.mark.parametrize(
    "scope,actor,status",
    [
        ("music-room/bot", UID, 200),
        ("music-room/ai-tools", UID, 200),
        ("music-room/bot music-room/ai-tools", UID, 200),
        ("music-room/bot", None, 403),
        ("music-room/ai-tools", None, 403),
        ("music-room/ai-tools:me", UID, 401),
        ("music-room/bot", "not-an-id", 401),
        ("users", UID, 401),
        ("music-room", UID, 401),
        ("music-room/s2s", UID, 403),
        ("music-room/bot-extra", UID, 403),
        ("music-room/bot:" + UID, UID, 401),
        ("printers/bot", UID, 401),
    ],
)
def test_signed_actor_only(app, make_service_token, scope, actor, status, caplog):
    token = make_service_token(scope, actor=actor, sub="unlisted-service")
    response = TestClient(app).get(
        "/profile",
        headers={"Authorization": "Bearer " + token, "X-Innohassle-User-Id": Other, "X-Telegram-User-Id": "42"},
    )
    assert response.status_code == status
    assert token not in caplog.text
    records = [
        record.getMessage() for record in caplog.records if record.getMessage().startswith("Service authorization ")
    ]
    assert len(records) == 1
    audit = json.loads(records[0].removeprefix("Service authorization "))
    assert audit["operation"] == "/profile"
    if status == 200:
        assert response.json() == UID
        assert audit["sub"] == "unlisted-service" and audit["act_sub"] == UID
        assert audit["accepted"] == str(Bot if Bot.scope in scope.split() else AI)


def test_missing_is_not_invalid(app, make_service_token):
    client = TestClient(app)
    assert client.get("/profile").json() is None
    for header in ["", "Basic abc", "Bearer", "Bearer invalid"]:
        assert client.get("/profile", headers={"Authorization": header}).status_code == 401
    auth = ("Authorization", "Bearer " + make_service_token("music-room/bot", actor=UID))
    assert client.get("/profile", headers=[auth, auth]).status_code == 401
    assert client.get("/s2s/all").status_code == 401
    expired = make_service_token(AI.scope, actor=UID, expires_in_seconds=-1)
    assert client.get("/profile", headers={"Authorization": f"Bearer {expired}"}).status_code == 401


def test_owner_only_on_opted_in_routes(app, make_service_token, make_internal_token):
    client = TestClient(app)
    for token, expected in [
        (make_internal_token("music-room", uid=UID), [403, 403, 403]),
        (make_service_token(S2S.scope), [200, 200, 200]),
        (make_service_token(AI.scope, actor=UID), [403, 403, 403]),
        (make_service_token(S2S.scope + ":me"), [401, 401, 401]),
        (make_internal_token("music-room", scope="clubs/s2s", act_sub="all"), [401, 401, 401]),
        (make_service_token(S2S.scope, actor=UID), [403, 200, 403]),
    ]:
        assert [
            client.get("/s2s/" + path, headers={"Authorization": "Bearer " + token}).status_code
            for path in ("all", "own/guard-author@innopolis.university", "own/other@example.com")
        ] == expected


@pytest.mark.parametrize("production", [True, False])
def test_nested_openapi(app, production):
    configure_service_openapi(app, production=production)
    schema = app.openapi()
    profile = schema["paths"]["/profile"]["get"]
    assert profile["x-accepts"] == [
        "UserJWT",
        "ServiceJWT(music-room/bot, act_sub=uid)",
        "ServiceJWT(music-room/ai-tools, act_sub=uid)",
        "NoToken",
    ]
    assert ({"Session": []} in profile["security"]) == production
    assert {} in profile["security"]
    assert len(app.openapi()["paths"]["/profile"]["get"]["parameters"]) == 2
    assert schema["paths"]["/s2s/all"]["get"]["x-accepts"] == [str(S2S)]


@pytest.mark.parametrize(
    "path,options",
    [
        ("/s2s/private", [ServiceJWT("printers/bot", act_sub="uid")]),
        ("/ordinary", [ServiceJWT("printers/bot", act_sub="uid")]),
    ],
)
def test_startup_rejects_foreign_grants(path, options):
    app = FastAPI()

    @app.get(path, dependencies=[Depends(Accept(*options))])
    def invalid():
        return None

    with pytest.raises(ValueError, match=path):
        validate_routes(app, "music-room")


def test_typos_fail_on_declaration():
    with pytest.raises(ValueError):
        ServiceJWT("music-room/boo", act_sub="uid")


def test_verification_outage_is_not_an_invalid_token(app, monkeypatch):
    async def unavailable(token):
        raise VerificationKeysUnavailableError

    monkeypatch.setattr(app.state.inh_accounts, "verify", unavailable)
    response = TestClient(app).get("/profile", headers={"Authorization": "Bearer token"})
    assert response.status_code == 503


def test_equivalent_dependencies_verify_once(app, make_internal_token, monkeypatch):
    from unittest.mock import AsyncMock

    from src.auth import UserDep

    sdk = app.state.inh_accounts
    verify = AsyncMock(wraps=sdk.verify)
    monkeypatch.setattr(sdk, "verify", verify)

    @app.get("/twice")
    def twice(first: UserDep, second: Annotated[Auth, Depends(Accept(UserJWT()))]):
        return first.user.uid == second.user.uid

    token = make_internal_token("music-room", uid=UID)
    response = TestClient(app).get("/twice", headers={"Authorization": f"Bearer {token}"})
    assert response.json() is True
    verify.assert_awaited_once_with(token)


def test_first_accepted_scope_controls_roles(app, make_internal_token):
    @app.get("/bot")
    def bot(auth: Annotated[Auth, Depends(Accept(Bot, AI))]):
        return auth.via_bot, auth.via_ai, auth.user.roles

    @app.get("/ai")
    def ai(auth: Annotated[Auth, Depends(Accept(AI, Bot))]):
        return auth.via_bot, auth.via_ai, auth.user.roles

    token = make_internal_token(
        "music-room",
        scope=f"{AI.scope} {Bot.scope}",
        act_sub=UID,
        email="user@example.org",
        roles=["student", "innohassle_admin"],
    )
    client = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    assert client.get("/bot").json() == [True, False, ["student", "innohassle_admin"]]
    assert client.get("/ai").json() == [False, True, ["student"]]


def test_user_ownership_requires_matching_email(app, make_internal_token):
    @app.get("/user/{email}")
    def own(email: str, auth: Annotated[Auth, Depends(Accept(User, OwnerBound))]):
        auth.require_owner_email(email)

    token = make_internal_token("music-room", uid=UID, email="self@example.com")
    client = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    assert client.get("/user/self@example.com").status_code == 200
    assert client.get("/user/other").status_code == 403


def test_shared_route_accepts_users_bots_and_services_without_a_prefix(app, make_internal_token, make_service_token):
    @app.get("/export")
    def export(auth: Annotated[Auth, Depends(Accept(User, Bot, S2S))]):
        return "all" if auth.matched == S2S else auth.user.uid

    validate_routes(app, "music-room")
    client = TestClient(app)
    for token, expected in [
        (make_internal_token("music-room", uid=UID), UID),
        (make_service_token(Bot.scope, actor=UID), UID),
        (make_service_token(S2S.scope), "all"),
    ]:
        assert client.get("/export", headers={"Authorization": "Bearer " + token}).json() == expected
    assert client.get("/export").status_code == 401
