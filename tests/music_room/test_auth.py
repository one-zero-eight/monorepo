import pytest
from fastapi.testclient import TestClient

from tests.conftest_auth import MakeUserToken
from tests.conftest_runtime_settings import MUSIC_ROOM_BOT_TOKEN
from tests.music_room.conftest import REGISTERED_TELEGRAM_ID, bot_user_headers


def test_missing_credentials_are_rejected(music_room_client: TestClient):
    response = music_room_client.get("/users/")
    assert response.status_code == 401
    assert response.json()["detail"] == "Credentials not provided"


@pytest.mark.parametrize(
    "token",
    [
        "invalid-token",
        f"abc:{MUSIC_ROOM_BOT_TOKEN}",
        f"{REGISTERED_TELEGRAM_ID}:123456789:other-bot-token",
    ],
)
def test_invalid_credentials_are_rejected(music_room_client: TestClient, token: str):
    response = music_room_client.get("/users/", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Unable to verify credentials"


def test_service_api_key_and_bot_token_access_service_endpoints(
    music_room_client: TestClient, registered_user: dict, api_key_headers: dict, bot_headers: dict
):
    for headers in (api_key_headers, bot_headers):
        response = music_room_client.get("/users/", headers=headers)
        assert response.status_code == 200
        assert [user["telegram_id"] for user in response.json()] == [REGISTERED_TELEGRAM_ID]


def test_service_credentials_without_user_cannot_access_user_endpoints(
    music_room_client: TestClient, registered_user: dict, api_key_headers: dict, bot_headers: dict
):
    for headers in (api_key_headers, bot_headers):
        assert music_room_client.get("/users/me", headers=headers).status_code == 403


def test_bot_token_on_behalf_of_telegram_user_resolves_music_room_user(
    music_room_client: TestClient, registered_user: dict
):
    response = music_room_client.get("/users/me", headers=bot_user_headers(REGISTERED_TELEGRAM_ID))
    assert response.status_code == 200
    assert response.json()["id"] == registered_user["id"]


def test_bot_token_of_unregistered_telegram_user_has_no_music_room_user(music_room_client: TestClient):
    assert music_room_client.get("/users/me", headers=bot_user_headers(4242)).status_code == 403


def test_user_token_resolves_music_room_user_through_accounts(
    music_room_client: TestClient, registered_user: dict, make_user_token: MakeUserToken
):
    token = make_user_token(uid="test-user-1", email="test-user-1@innopolis.university")
    response = music_room_client.get("/users/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json()["email"] == "test-user-1@innopolis.university"


def test_user_token_cannot_access_service_endpoints(
    music_room_client: TestClient, registered_user: dict, make_user_token: MakeUserToken
):
    token = make_user_token(uid="test-user-1", email="test-user-1@innopolis.university")
    assert music_room_client.get("/users/", headers={"Authorization": f"Bearer {token}"}).status_code == 403


def test_user_token_of_unknown_accounts_user_is_rejected(music_room_client: TestClient, make_user_token: MakeUserToken):
    token = make_user_token(uid="unknown-user", email="unknown@innopolis.university")
    assert music_room_client.get("/users/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_unlinked_bot_actor_cannot_register_another_telegram_user(music_room_client: TestClient):
    response = music_room_client.post(
        "/auth/registration", params={"telegram_id": REGISTERED_TELEGRAM_ID}, headers=bot_user_headers(4242)
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "User did not connect telegram in InNoHassle-Accounts"


def test_sync_telegram_alias_requires_bot_token_without_user(
    music_room_client: TestClient, registered_user: dict, bot_headers: dict
):
    body = {"telegram_id": REGISTERED_TELEGRAM_ID, "username": "new_alias"}
    forbidden = music_room_client.post(
        "/users/sync_telegram_alias", json=body, headers=bot_user_headers(REGISTERED_TELEGRAM_ID)
    )
    assert forbidden.status_code == 403
    response = music_room_client.post("/users/sync_telegram_alias", json=body, headers=bot_headers)
    assert response.status_code == 200
    assert response.json() == registered_user["id"]
    me = music_room_client.get("/users/me", headers=bot_user_headers(REGISTERED_TELEGRAM_ID)).json()
    assert me["alias"] == "new_alias"
