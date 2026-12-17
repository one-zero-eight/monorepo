import json

import pytest
from fastapi.testclient import TestClient

from src.inh_accounts_sdk import inh_accounts


def test_development_json_token_uses_current_accounts_record(
    music_room_client: TestClient, registered_user: dict, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(inh_accounts, "mock", True)
    token = json.dumps({"innohassle_id": "test-user-1", "email": "stale@innopolis.university", "telegram_id": 9999})
    response = music_room_client.get("/users/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json()["id"] == registered_user["id"]
    assert response.json()["email"] == "test-user-1@innopolis.university"
    assert response.json()["telegram_id"] == 1001
