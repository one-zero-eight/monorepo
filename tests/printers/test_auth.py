import pytest
from fastapi.testclient import TestClient

from tests.conftest_auth import MakeUserToken
from tests.conftest_runtime_settings import PRINTERS_BOT_TOKEN
from tests.metrics import assert_metrics_contract
from tests.printers.conftest import ACTOR


def test_startup_and_metrics(printers_client: TestClient):
    assert printers_client.get("/openapi.json").status_code == 200
    assert_metrics_contract(printers_client, "printers")


def test_bot_user_is_resolved_via_accounts(printers_client: TestClient, printers_headers: dict):
    response = printers_client.get("/users/my_id", headers=printers_headers)
    assert response.status_code == 200
    assert response.json() == ACTOR


def test_jwt_returns_accounts_id(printers_client: TestClient, make_user_token: MakeUserToken):
    token = make_user_token(uid="507f1f77bcf86cd799439050", email="test-user-1@innopolis.university")
    response = printers_client.get("/users/my_id", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json() == "507f1f77bcf86cd799439050"


@pytest.mark.parametrize(
    "token",
    [
        None,
        "wrong-token",
        PRINTERS_BOT_TOKEN,
        f"unknown:{PRINTERS_BOT_TOKEN}",
        f"9999:{PRINTERS_BOT_TOKEN}",
        "1001:wrong-bot-token",
    ],
)
def test_rejected_credentials(printers_client: TestClient, token: str | None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    response = printers_client.get("/users/my_id", headers=headers)
    assert response.status_code == 401
