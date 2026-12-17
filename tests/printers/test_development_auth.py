import json

import pytest
from fastapi.testclient import TestClient

from src.inh_accounts_sdk import inh_accounts


def test_development_json_token_resolves_id_and_rejects_bad_tokens(
    printers_client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(inh_accounts, "mock", True)
    monkeypatch.setattr(inh_accounts, "key_set", {"keys": []})
    token = json.dumps({"innohassle_id": "test-user-1", "email": "test-user-1@innopolis.university"})
    response = printers_client.get("/users/my_id", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json() == "test-user-1"
    invalid = printers_client.get("/users/my_id", headers={"Authorization": "Bearer invalid"})
    assert invalid.status_code == 401
