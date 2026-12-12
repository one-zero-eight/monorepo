import json

from fastapi.testclient import TestClient


def test_unsigned_development_json_is_rejected(printers_client: TestClient):
    token = json.dumps({"innohassle_id": "developer", "email": "self@innopolis.university"})
    assert printers_client.get("/users/my_id", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert printers_client.get("/users/my_id", headers={"Authorization": "Bearer invalid"}).status_code == 401
