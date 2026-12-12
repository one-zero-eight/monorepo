"""Service access to club roles and pending updates."""

import datetime as dtm

import httpx
import pytest
from pydantic import SecretStr

from scripts.service_openapi import select_service_operations
from src.auth.service_to_service import service_client
from src.clients.clubs import ClubsClient
from src.clubs.modules.users import users_repo
from src.clubs.mongo import Club, PendingClubUpdate, UserRole
from src.common_config import ServiceToServiceSettings
from src.events.clubs_client import get_clubs, list_all_clubs, list_owned_clubs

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


def test_generated_club_does_not_expose_pending_updates(clubs_client):
    selected = select_service_operations("clubs", clubs_client.app)
    assert "PublicClub" in selected["components"]["schemas"]
    assert "pending_update" not in selected["components"]["schemas"]["PublicClub"]["properties"]


def test_actual_events_adapter_uses_process_scope_and_target_over_signed_clubs_http(
    clubs_client, seeded, make_internal_token, caplog, caller_accounts
):

    token = make_internal_token("clubs", scope="clubs/s2s", act_sub="all", sub="any-integration-caller")

    async def roundtrip() -> None:
        integration = ServiceToServiceSettings(api_url="http://receiver", local_token=SecretStr(token))
        async with service_client(
            caller_accounts, integration, "clubs", ClubsClient, transport=httpx.ASGITransport(app=clubs_client.app)
        ) as adapter:
            assert (await list_owned_clubs(adapter, ACTOR))[0].club_id == seeded
            assert await list_owned_clubs(adapter, OTHER) == []
            assert (await list_all_clubs(adapter))[0].club_id == seeded
            club = (await get_clubs(adapter, {seeded}))[seeded]
            assert club.title == "Approved"
            assert club.slug == "approved"

    clubs_client.portal.call(roundtrip)
    assert '"sub": "any-integration-caller"' in caplog.text
    assert '"operation": "/s2s/clubs/owned-by/{innohassle_id}"' in caplog.text
    assert token not in caplog.text
