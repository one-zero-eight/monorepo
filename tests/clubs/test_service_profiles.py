"""Signed HTTP grants and real stored club-role/public projection contracts."""

import datetime as dtm

import httpx
import pytest
from pydantic import SecretStr

from scripts.service_openapi import select_service_operations
from src.auth.scopes import ACCOUNTS_ID_HEADER
from src.clubs.modules.users import users_repo
from src.clubs.mongo import Club, PendingClubUpdate, UserRole
from tests.auth_contract import service_scopes

ACTOR = "507f1f77bcf86cd799439011"
OTHER = "507f1f77bcf86cd799439012"
EMAIL = "guard-author@innopolis.university"


def credentials(make_service_token, scope="clubs/ai-tools", actor=ACTOR):
    return {"Authorization": f"Bearer {make_service_token(scope, actor=actor)}"}


@pytest.fixture
def seeded(clubs_client):
    async def seed():
        await users_repo.change_role_of_user(ACTOR, UserRole.ADMIN)
        club = await Club(
            slug="approved",
            title="Approved",
            short_description="Public short",
            description="Public description",
            type="tech",
            leader_innohassle_id=ACTOR,
            pending_update=PendingClubUpdate(
                submitted_at=dtm.datetime.now(dtm.UTC),
                title="Private pending title",
                description="Private pending description",
                logo_file_id="private-pending-logo",
                leader_innohassle_id=OTHER,
            ),
        ).create()
        return str(club.id)

    return clubs_client.portal.call(seed)


def test_ai_admin_gets_only_public_catalog_and_approved_leader_contacts(
    clubs_client, seeded, make_service_token, make_user_token
):
    ai = credentials(make_service_token)
    ordinary = {"Authorization": f"Bearer {make_user_token(ACTOR, EMAIL)}"}
    admin = clubs_client.get("/clubs/", headers=ordinary)
    assert admin.status_code == 200
    assert admin.json()[0]["pending_update"]["title"] == "Private pending title"
    public = clubs_client.get("/clubs/")
    ai_catalog = clubs_client.get("/clubs/", headers=ai)
    assert public.status_code == ai_catalog.status_code == 200
    assert public.json() == ai_catalog.json()
    assert ai_catalog.json()[0]["pending_update"] is None
    assert "private-pending-logo" not in ai_catalog.text
    leaders = clubs_client.get("/leaders/", headers=ai)
    assert leaders.status_code == 200
    assert set(leaders.json()) == {ACTOR}
    assert leaders.json()[ACTOR]["email"] == EMAIL  # Existing intentionally public contact field.
    assert leaders.json() == clubs_client.get("/leaders/").json()
    after = clubs_client.get(f"/clubs/by-id/{seeded}", headers=ordinary)
    assert after.json()["pending_update"]["title"] == "Private pending title"


@pytest.mark.parametrize(
    "scope,actor,status",
    [
        ("clubs/ai-tools", None, 403),
        ("users", ACTOR, 401),
        ("clubs", ACTOR, 401),
        ("events/ai-tools", ACTOR, 401),
        ("clubs/bot", ACTOR, 403),
        ("clubs/s2s", ACTOR, 403),
        ("clubs/ai-tools:me", None, 401),
    ],
)
@pytest.mark.parametrize("path", ["/clubs/", "/leaders/"])
def test_ai_receiving_operations_enforce_exact_additive_identity(
    clubs_client, make_service_token, scope, actor, status, path
):
    assert clubs_client.get(path, headers=credentials(make_service_token, scope, actor)).status_code == status


@pytest.mark.parametrize("path", ["/clubs/", "/leaders/"])
def test_both_ai_operations_check_signed_identity_only(clubs_client, make_service_token, make_user_token, path):
    expired = {
        "Authorization": f"Bearer {make_service_token('clubs/ai-tools', expires_in_seconds=-1)}",
        ACCOUNTS_ID_HEADER: ACTOR,
    }
    assert clubs_client.get(path, headers=expired).status_code == 401
    user = {"Authorization": f"Bearer {make_user_token(ACTOR, EMAIL)}", ACCOUNTS_ID_HEADER: OTHER}
    assert clubs_client.get(path, headers=user).status_code == 200
    telegram = {**credentials(make_service_token, actor=None), "X-Telegram-User-Id": "1001"}
    assert clubs_client.get(path, headers=telegram).status_code == 403


@pytest.mark.parametrize("operation", ["catalog", "by-id", "owned-by"])
@pytest.mark.parametrize("scope", ["users", "clubs/ai-tools", "events/s2s", "clubs/s2s:me", f"clubs/s2s:{ACTOR}"])
def test_s2s_operations_reject_legacy_wrong_profile_or_bound_grants(
    clubs_client, seeded, make_service_token, operation, scope
):
    paths = {
        "catalog": "/s2s/clubs/",
        "by-id": f"/s2s/clubs/by-id/{seeded}",
        "owned-by": f"/s2s/clubs/owned-by/{ACTOR}",
    }
    assert clubs_client.get(paths[operation], headers=credentials(make_service_token, scope, None)).status_code == (
        403 if scope.startswith("clubs/") and ":" not in scope else 401
    )


@pytest.mark.parametrize("operation", ["catalog", "by-id", "owned-by"])
def test_s2s_restricts_developer_keys_to_owner_and_rejects_user_and_static_tokens(
    clubs_client, seeded, make_service_token, make_user_token, operation
):
    paths = {
        "catalog": "/s2s/clubs/",
        "by-id": f"/s2s/clubs/by-id/{seeded}",
        "owned-by": f"/s2s/clubs/owned-by/{ACTOR}",
    }
    path = paths[operation]
    assert (
        clubs_client.get(path, headers={"Authorization": f"Bearer {make_user_token(ACTOR, EMAIL)}"}).status_code == 403
    )
    owner = credentials(make_service_token, "clubs/s2s")
    assert clubs_client.get(path, headers=owner).status_code == (200 if operation == "owned-by" else 403)
    assert clubs_client.get(f"/s2s/clubs/owned-by/{OTHER}", headers=owner).status_code == 403
    assert clubs_client.get(path, headers={"Authorization": "Bearer test-clubs-api-key"}).status_code == 401


def test_s2s_public_dto_and_explicit_owned_target_never_expose_pending(clubs_client, seeded, make_service_token):
    auth = credentials(make_service_token, "clubs/s2s", None)
    catalog = clubs_client.get("/s2s/clubs/", headers=auth)
    single = clubs_client.get(f"/s2s/clubs/by-id/{seeded}", headers=auth)
    assert catalog.status_code == single.status_code == 200
    assert catalog.json() == [single.json()]
    assert single.json()["title"] == "Approved"
    assert "pending_update" not in single.json()
    assert "Private" not in single.text
    assert "private-pending-logo" not in single.text
    owned = clubs_client.get(f"/s2s/clubs/owned-by/{ACTOR}", headers=auth)
    assert owned.status_code == 200
    assert owned.json() == [{"club_id": seeded, "title": "Approved"}]
    assert clubs_client.get(f"/s2s/clubs/owned-by/{OTHER}", headers=auth).json() == []
    assert clubs_client.get(f"/clubs/owned-by/{ACTOR}", headers=auth).status_code == 404


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/clubs/by-id/{id}"),
        ("GET", "/clubs/by-slug/approved"),
        ("GET", "/leaders/by-club-id/{id}"),
        ("GET", "/leaders/by-club-slug/approved"),
        ("GET", "/clubs/by-id/{id}/logo"),
        ("GET", "/clubs/by-id/{id}/pending-logo"),
        ("GET", "/clubs/description-images/some-image"),
        ("GET", "/clubs/pending-updates"),
        ("GET", "/users/me"),
        ("POST", "/users/change_role"),
        ("POST", "/clubs/"),
        ("POST", "/clubs/by-id/{id}"),
        ("POST", "/clubs/by-slug/approved"),
        ("DELETE", "/clubs/by-id/{id}"),
        ("POST", "/clubs/by-id/{id}/approve-update"),
        ("POST", "/clubs/by-id/{id}/reject-update"),
        ("POST", "/clubs/by-id/{id}/logo"),
        ("POST", "/clubs/by-id/{id}/description-images"),
    ],
)
@pytest.mark.parametrize("scope", ["clubs/ai-tools", "clubs/s2s"])
def test_ai_admin_and_leader_has_no_adjacent_preview_asset_or_management_authority(
    clubs_client, seeded, make_service_token, method, path, scope
):
    response = clubs_client.request(
        method, path.format(id=seeded), headers=credentials(make_service_token, scope), json={}
    )
    assert response.status_code == 403


def test_ordinary_leader_keeps_pending_preview_but_ai_leader_never_gets_it(
    clubs_client, seeded, make_service_token, make_user_token
):
    clubs_client.portal.call(users_repo.change_role_of_user, ACTOR, UserRole.DEFAULT)
    auth = {"Authorization": f"Bearer {make_user_token(ACTOR, EMAIL)}"}
    assert clubs_client.get("/clubs/", headers=auth).json()[0]["pending_update"] is not None
    assert clubs_client.get("/clubs/", headers=credentials(make_service_token)).json()[0]["pending_update"] is None


def test_generated_ai_client_roundtrips_current_actor_and_public_dto(clubs_client, seeded, make_service_token):
    from src.clients.clubs import ClubsClient

    async def roundtrip() -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=clubs_client.app)) as http:
            api = ClubsClient(
                http,
                "http://receiver",
                headers={"Authorization": "Bearer " + make_service_token("clubs/ai-tools", actor=ACTOR)},
            )
            catalog = await api.get_clubs_list_clubs__get()
            assert catalog[0].id == seeded
            assert catalog[0].pending_update is None
            leaders = await api.get_all_leaders_leaders__get()
            leader = leaders[ACTOR]
            assert leader is not None
            assert leader.email == EMAIL
            assert not hasattr(api, "create_club_clubs__post")
            assert not hasattr(api, "get_me_users_me_get")

    clubs_client.portal.call(roundtrip)


def test_runtime_metadata_and_generated_subset_are_exact(clubs_client):
    schema = clubs_client.app.openapi()
    marked = {
        (method.upper(), path): service_scopes(operation)
        for path, item in schema["paths"].items()
        for method, operation in item.items()
        if isinstance(operation, dict) and service_scopes(operation)
    }
    assert marked == {
        ("GET", "/clubs/"): ["clubs/ai-tools"],
        ("GET", "/leaders/"): ["clubs/ai-tools"],
        ("GET", "/s2s/clubs/"): ["clubs/s2s"],
        ("GET", "/s2s/clubs/by-id/{id}"): ["clubs/s2s"],
        ("GET", "/s2s/clubs/owned-by/{innohassle_id}"): ["clubs/s2s"],
    }
    selected = select_service_operations("clubs", schema)
    assert set(selected["paths"]) == {path for _, path in marked}
    assert "PublicClub" in selected["components"]["schemas"]
    assert "pending_update" not in selected["components"]["schemas"]["PublicClub"]["properties"]


def test_actual_events_adapter_uses_process_scope_and_target_over_signed_clubs_http(
    clubs_client, seeded, make_internal_token, monkeypatch, caplog, caller_accounts
):
    from src.events.clubs_client import ClubsClient
    from src.events.config import settings

    token = make_internal_token("clubs", scope="clubs/s2s", act_sub="all", sub="any-integration-caller")
    monkeypatch.setattr(settings.clubs, "local_token", SecretStr(token))

    async def roundtrip() -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=clubs_client.app)) as http:
            adapter = ClubsClient("http://receiver")
            adapter.start(caller_accounts, http=http)
            assert (await adapter.list_owned_clubs(ACTOR))[0].club_id == seeded
            assert await adapter.list_owned_clubs(OTHER) == []
            assert (await adapter.list_all_clubs())[0].club_id == seeded
            club = (await adapter.get_clubs({seeded}))[seeded]
            assert club.title == "Approved"
            assert club.slug == "approved"

    clubs_client.portal.call(roundtrip)
    assert '"sub": "any-integration-caller"' in caplog.text
    assert f'"innohassle_id": "{ACTOR}"' in caplog.text
    assert '"club_id":' in caplog.text
    assert token not in caplog.text
