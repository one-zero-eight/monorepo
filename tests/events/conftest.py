"""Events app client, per-test Mongo/MinIO isolation, and Clubs service mock."""

import re
from typing import cast

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.common_beanie import BeanieStore
from src.common_minio import MinioStore

CLUB_ID = "64b7de000000000000000001"
CLUB_SLUG = "test-club"
CLUB_TITLE = "Test Club"
CLUB_ID_2 = "64b7de000000000000000002"
CLUB_SLUG_2 = "other-club"
CLUB_TITLE_2 = "Other Club"


def club_payload(club_id: str = CLUB_ID, slug: str = CLUB_SLUG, title: str = CLUB_TITLE) -> dict:
    """A complete persisted club response from the Clubs API."""
    return {
        "id": club_id,
        "is_active": True,
        "slug": slug,
        "title": title,
        "short_description": "A university club",
        "description": "Club activities and events",
        "logo_file_id": None,
        "type": "hobby",
        "leader_innohassle_id": None,
        "links": [],
        "sport_id": None,
    }


@pytest.fixture(scope="session")
def clubs_owned_by() -> dict[str, list[dict]]:
    """Mapping innohassle_id → list of owned clubs served by the mocked Clubs API."""
    return {}


@pytest.fixture(scope="session")
def clubs_by_id() -> dict[str, dict]:
    """Mapping club_id → club payload served by the mocked Clubs API."""
    return {}


@pytest.fixture(scope="session")
def mock_clubs_service(clubs_owned_by: dict[str, list[dict]], clubs_by_id: dict[str, dict]):
    def owned_by_handler(request: httpx.Request) -> httpx.Response:
        innohassle_id = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json=clubs_owned_by.get(innohassle_id, []))

    def by_id_handler(request: httpx.Request) -> httpx.Response:
        club_id = request.url.path.rsplit("/", 1)[-1]
        club = clubs_by_id.get(club_id)
        if club is None:
            return httpx.Response(404, json={"detail": "Club not found"})
        return httpx.Response(200, json=club)

    def all_clubs_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=list(clubs_by_id.values()))

    from src.events.config import settings

    api_url = settings.clubs_integration.api_url
    assert api_url is not None

    with respx.mock(assert_all_mocked=True, assert_all_called=False) as respx_mock:
        respx_mock.get(url__regex=rf"{re.escape(api_url)}/s2s/clubs/owned-by/.+").mock(side_effect=owned_by_handler)
        respx_mock.get(url__regex=rf"{re.escape(api_url)}/s2s/clubs/by-id/.+").mock(side_effect=by_id_handler)
        respx_mock.get(f"{api_url}/s2s/clubs/").mock(side_effect=all_clubs_handler)
        yield


@pytest.fixture(scope="session")
def events_client(request: pytest.FixtureRequest):
    request.getfixturevalue("mock_inh_accounts_http")
    request.getfixturevalue("mock_clubs_service")
    from src.migrations import migrate_service

    migrate_service("events")
    from src.events import app as events_module

    with TestClient(events_module.app) as client:
        yield client


@pytest.fixture(autouse=True)
def clean_up_stores_per_test(request: pytest.FixtureRequest):
    """Shared events DB and MinIO bucket; wipe documents and objects before each test."""
    if "events_client" not in request.fixturenames:
        yield
        return

    client: TestClient = request.getfixturevalue("events_client")
    portal = client.portal
    assert portal is not None

    app = cast(FastAPI, client.app)
    beanie_store: BeanieStore = app.state.beanie_store
    minio_store: MinioStore = app.state.minio_store

    portal.call(beanie_store.clear_database)
    minio_store.clear_bucket()

    yield


def _ensure_mock_user(inh_accounts_mock_users: dict, uid: str, email: str, name: str) -> None:
    if uid in inh_accounts_mock_users:
        return
    import datetime as dtm

    now = dtm.datetime.now(dtm.UTC).isoformat()
    inh_accounts_mock_users[uid] = {
        "id": uid,
        "innopolis_info": {
            "email": email,
            "name": name,
            "is_student": True,
            "is_staff": False,
            "is_college": False,
            "updated_at": now,
        },
        "innohassle_admin": False,
    }


@pytest.fixture
def club_leader_headers(
    auth_header_factory,
    clubs_owned_by: dict[str, list[dict]],
    clubs_by_id: dict[str, dict],
    inh_accounts_mock_users: dict,
):
    _ensure_mock_user(
        inh_accounts_mock_users, "507f1f77bcf86cd799439053", "club-leader@innopolis.university", "Club Leader One"
    )
    clubs_owned_by["507f1f77bcf86cd799439053"] = [{"club_id": CLUB_ID, "title": CLUB_TITLE}]
    clubs_by_id[CLUB_ID] = club_payload()
    return auth_header_factory("507f1f77bcf86cd799439053", "club-leader@innopolis.university")


@pytest.fixture
def other_club_leader_headers(
    auth_header_factory,
    clubs_owned_by: dict[str, list[dict]],
    clubs_by_id: dict[str, dict],
    inh_accounts_mock_users: dict,
):
    _ensure_mock_user(
        inh_accounts_mock_users, "507f1f77bcf86cd799439054", "club-leader-2@innopolis.university", "Club Leader Two"
    )
    clubs_owned_by["507f1f77bcf86cd799439054"] = [{"club_id": CLUB_ID_2, "title": CLUB_TITLE_2}]
    clubs_by_id[CLUB_ID_2] = club_payload(CLUB_ID_2, CLUB_SLUG_2, CLUB_TITLE_2)
    return auth_header_factory("507f1f77bcf86cd799439054", "club-leader-2@innopolis.university")


@pytest.fixture
def club_moderator_headers(
    auth_header_factory,
    clubs_by_id: dict[str, dict],
    inh_accounts_mock_users: dict,
):
    _ensure_mock_user(
        inh_accounts_mock_users, "507f1f77bcf86cd799439056", "club-moderator@innopolis.university", "Club Moderator One"
    )
    clubs_by_id[CLUB_ID] = club_payload()
    clubs_by_id[CLUB_ID_2] = club_payload(CLUB_ID_2, CLUB_SLUG_2, CLUB_TITLE_2)
    return auth_header_factory("507f1f77bcf86cd799439056", "club-moderator@innopolis.university")


@pytest.fixture
def plain_user_headers(auth_header_factory):
    return auth_header_factory("507f1f77bcf86cd799439055", "plain-user@innopolis.university")
