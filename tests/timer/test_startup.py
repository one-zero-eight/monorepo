import pytest
from fastapi.testclient import TestClient

from tests.metrics import assert_metrics_contract


def test_timer_app_startup(timer_client: TestClient):
    response = timer_client.get("/openapi.json")
    assert response.status_code == 200
    assert response.json()["info"]["title"] == "InNoHassle Timer API"
    assert_metrics_contract(timer_client, "timer")


@pytest.mark.parametrize(
    ("path", "method"),
    [
        ("/timers/{timer_id}", "get"),
        ("/timers/{timer_id}", "put"),
        ("/timers/{timer_id}", "delete"),
        ("/timers/{timer_id}/invitations", "post"),
    ],
)
def test_timer_openapi_documents_not_found(timer_client: TestClient, path: str, method: str):
    response = timer_client.get("/openapi.json")
    assert response.status_code == 200
    responses = response.json()["paths"][path][method]["responses"]
    assert "404" in responses
    # Resource permission failures remain hidden as 404, but shared user-only
    # authentication explicitly rejects service credentials with 403.
    assert "403" in responses
