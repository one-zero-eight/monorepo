"""Signed Maps receiver policy, public parity and actual generated DTO contracts."""

import httpx
import pytest
from fastapi.testclient import TestClient

from scripts.service_openapi import select_service_operations
from src.auth.scopes import ACCOUNTS_ID_HEADER
from tests.auth_contract import service_scopes

ACTOR = "507f1f77bcf86cd799439011"
OTHER = "507f1f77bcf86cd799439012"


def credentials(make_service_token, scope="maps/ai-tools", actor=ACTOR):
    return {"Authorization": f"Bearer {make_service_token(scope, actor=actor)}"}


@pytest.mark.parametrize("path", ["/scenes/", "/scenes/areas/search?query=305"])
@pytest.mark.parametrize(
    "scope,actor,status",
    [
        ("maps/ai-tools", ACTOR, 200),
        ("maps/ai-tools", None, 403),
        ("users", ACTOR, 401),
        ("maps", ACTOR, 401),
        ("maps/bot", ACTOR, 403),
        ("maps/s2s", ACTOR, 403),
        ("events/ai-tools", ACTOR, 401),
        ("maps/ai-tools:me", None, 401),
    ],
)
def test_exact_receiving_profiles_and_signed_actors(maps_client, make_service_token, path, scope, actor, status):
    assert maps_client.get(path, headers=credentials(make_service_token, scope, actor)).status_code == status


@pytest.mark.parametrize("path", ["/scenes/", "/scenes/areas/search?query=305"])
def test_ai_map_projection_equals_public_and_user_projection(maps_client, make_service_token, make_user_token, path):
    public = maps_client.get(path)
    ai = maps_client.get(path, headers=credentials(make_service_token))
    user = maps_client.get(
        path, headers={"Authorization": f"Bearer {make_user_token(ACTOR, 'guard-author@innopolis.university')}"}
    )
    assert public.status_code == ai.status_code == user.status_code == 200
    assert ai.json() == public.json() == user.json()


def test_invalid_or_expired_identity_credentials_do_not_fall_back_to_public(
    maps_client, make_service_token, user_headers
):
    expired = {
        "Authorization": f"Bearer {make_service_token('maps/ai-tools', expires_in_seconds=-1)}",
        ACCOUNTS_ID_HEADER: ACTOR,
    }
    assert maps_client.get("/scenes/", headers=expired).status_code == 401
    assert maps_client.get("/scenes/", headers={**user_headers, ACCOUNTS_ID_HEADER: ACTOR}).status_code == 200
    assert maps_client.get("/scenes/", headers=credentials(make_service_token, actor="bad-id")).status_code == 401
    assert (
        maps_client.get(
            "/scenes/", headers={**credentials(make_service_token, actor=None), "X-Telegram-User-Id": "1001"}
        ).status_code
        == 403
    )
    assert (
        maps_client.get(
            "/scenes/", headers={**credentials(make_service_token), "X-Telegram-User-Id": "1001"}
        ).status_code
        == 200
    )
    assert maps_client.get("/scenes/areas/search", headers=credentials(make_service_token)).status_code == 422


def test_ai_cannot_use_pdf_or_an_invented_incoming_s2s(maps_client, make_service_token):
    assert maps_client.get("/pdf", headers=credentials(make_service_token)).status_code == 403
    assert maps_client.get("/s2s/scenes/", headers=credentials(make_service_token)).status_code == 404
    schema = maps_client.app.openapi()
    marked = {
        (method, path): service_scopes(operation)
        for path, item in schema["paths"].items()
        for method, operation in item.items()
        if isinstance(operation, dict) and service_scopes(operation)
    }
    assert marked == {("get", "/scenes/"): ["maps/ai-tools"], ("get", "/scenes/areas/search"): ["maps/ai-tools"]}
    assert set(select_service_operations("maps", schema)["paths"]) == {"/scenes/", "/scenes/areas/search"}


def test_generated_maps_client_import_and_signed_receiver_roundtrip(maps_client, make_service_token):
    from src.clients.maps import MapsClient

    async def roundtrip():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=maps_client.app)) as http:
            client = MapsClient(
                http,
                "http://receiver",
                headers={"Authorization": "Bearer " + make_service_token("maps/ai-tools", actor=ACTOR)},
            )
            scenes = await client.scenes_scenes()
            assert any(scene.scene_id == "university-floor-3" for scene in scenes)
            matches = await client.scenes_search_areas(query_arg="305")
            assert matches[0].scene_id == "university-floor-3"
            assert not hasattr(client, "scenes_export_pdf")

    maps_client.portal.call(roundtrip)


def test_maps_jwks_lifespan_and_no_credential_audit_logging(make_service_token, caplog):
    from src.accounts_runtime import get_accounts
    from src.maps.app import app

    token = make_service_token("maps/ai-tools", actor=ACTOR)
    with TestClient(app) as client:
        assert get_accounts("maps").key_set is not None
        assert (
            client.get("/scenes/", headers={"Authorization": f"Bearer {token}", ACCOUNTS_ID_HEADER: ACTOR}).status_code
            == 200
        )
    assert '"act_sub":' in caplog.text
    assert '"accepted": "ServiceJWT(maps/ai-tools, act_sub=uid)"' in caplog.text
    assert token not in caplog.text
