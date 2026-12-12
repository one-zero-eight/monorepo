"""The catalog contains all approved clubs and requires an unrestricted service grant."""

from fastapi.testclient import TestClient


def test_catalog_rejects_owner_bound_keys(clubs_client: TestClient, make_service_token):
    token = make_service_token("clubs/s2s", actor="507f1f77bcf86cd799439050")
    response = clubs_client.get("/s2s/clubs/", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403
