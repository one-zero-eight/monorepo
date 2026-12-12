import json

from fastapi.testclient import TestClient

from tests.music_room.conftest import ACTOR


def test_unsigned_development_json_is_not_an_authentication_credential(music_room_client: TestClient):
    token = json.dumps({"innohassle_id": ACTOR, "email": "self@innopolis.university", "telegram_id": 2001})
    response = music_room_client.get("/users/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
