import pytest
from fastapi.testclient import TestClient

from tests.conftest_runtime_settings import MUSIC_ROOM_API_KEY, MUSIC_ROOM_BOT_TOKEN
from tests.music_room.conftest import ACTOR, REGISTERED_TELEGRAM_ID


def test_missing_credentials_are_rejected(music_room_client: TestClient):
    response = music_room_client.get("/users/")
    assert response.status_code == 401
    assert response.json()["detail"] == "Credentials not provided"


@pytest.mark.parametrize(
    "token", ["invalid-token", MUSIC_ROOM_API_KEY, MUSIC_ROOM_BOT_TOKEN, f"2001:{MUSIC_ROOM_BOT_TOKEN}"]
)
def test_old_credentials_are_rejected(music_room_client, token):
    assert music_room_client.get("/users/", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_bot_actor_resolves_music_room_user(music_room_client, registered_user, bot_user_headers):
    response = music_room_client.get("/users/me", headers=bot_user_headers(REGISTERED_TELEGRAM_ID))
    assert response.status_code == 200
    assert response.json()["id"] == registered_user["id"]


def test_actorless_bot_and_s2s_cannot_access_user_endpoints(
    music_room_client, registered_user, bot_headers, s2s_headers
):
    assert music_room_client.get("/users/me", headers=bot_headers).status_code == 403
    assert music_room_client.get("/users/me", headers=s2s_headers).status_code == 403


def test_unknown_telegram_actor_is_rejected(music_room_client, bot_user_headers):
    assert music_room_client.get("/users/me", headers=bot_user_headers(4242)).status_code == 403


def test_current_user_token_still_resolves_local_user(music_room_client, registered_user, make_user_token):
    token = make_user_token(ACTOR, "old-email@innopolis.university")
    response = music_room_client.get("/users/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json()["email"] == "guard-author@innopolis.university"


def test_regular_user_cannot_access_admin_endpoints(music_room_client, registered_user, make_user_token):
    token = make_user_token(ACTOR, "guard-author@innopolis.university")
    assert music_room_client.get("/users/", headers={"Authorization": f"Bearer {token}"}).status_code == 403


def test_user_token_for_an_unregistered_actor_has_no_music_room_access(music_room_client, make_user_token):
    token = make_user_token("unknown-user", "unknown@innopolis.university")
    assert music_room_client.get("/users/me", headers={"Authorization": f"Bearer {token}"}).status_code == 403


def test_registration_never_uses_a_telegram_target_from_the_query(music_room_client, bot_user_headers):
    response = music_room_client.post(
        "/auth/registration", params={"telegram_id": REGISTERED_TELEGRAM_ID}, headers=bot_user_headers(2002)
    )
    assert response.status_code == 200
    assert response.json()["telegram_id"] == 2002
    operation = music_room_client.get("/openapi.json").json()["paths"]["/auth/registration"]["post"]
    assert all(parameter["name"] != "telegram_id" for parameter in operation.get("parameters", []))


def test_user_registration_takes_profile_only_from_signed_actor(music_room_client, make_internal_token):
    token = make_internal_token(
        "music-room",
        uid=ACTOR,
        email="signed@innopolis.university",
        name="Signed Actor",
        telegram_id=REGISTERED_TELEGRAM_ID,
        telegram_username="signed_alias",
    )
    response = music_room_client.post(
        "/auth/registration", params={"telegram_id": 2002}, headers={"Authorization": "Bearer " + token}
    )
    assert response.status_code == 200
    profile = response.json()
    assert profile["telegram_id"] == REGISTERED_TELEGRAM_ID
    assert profile["email"] == "signed@innopolis.university"
    assert profile["name"] == "Signed Actor" and profile["alias"] == "signed_alias"


def test_alias_sync_requires_the_real_requester_and_only_their_telegram_id(
    music_room_client, registered_user, bot_headers, bot_user_headers
):
    body = {"username": "new_alias"}
    assert music_room_client.post("/users/sync_telegram_alias", json=body, headers=bot_headers).status_code == 403
    assert (
        music_room_client.post(
            "/users/sync_telegram_alias",
            json={**body, "telegram_id": REGISTERED_TELEGRAM_ID},
            headers=bot_user_headers(2002),
        ).status_code
        == 422
    )
    response = music_room_client.post(
        "/users/sync_telegram_alias", json=body, headers=bot_user_headers(REGISTERED_TELEGRAM_ID)
    )
    assert response.status_code == 200
    assert response.json() == registered_user["id"]
    assert (
        music_room_client.get("/users/me", headers=bot_user_headers(REGISTERED_TELEGRAM_ID)).json()["alias"]
        == "new_alias"
    )
