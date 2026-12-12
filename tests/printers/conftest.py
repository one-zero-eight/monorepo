from collections.abc import Iterator
from unittest.mock import Mock
from uuid import uuid4

import cups
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from src.common_config import MongoDatabaseSettings
from tests.conftest_auth import MakeServiceToken

ACTOR = "507f1f77bcf86cd799439021"
OTHER = "507f1f77bcf86cd799439022"
TELEGRAM_ID = 3001


@pytest.fixture(scope="session")
def cups_server() -> Mock:
    server = Mock(spec=cups.Connection)
    server.printFile.return_value = 42
    server.getJobAttributes.return_value = {
        "job-state": 5,
        "job-state-reasons": "job-printing",
        "job-billing": ACTOR,
    }
    return server


@pytest.fixture(scope="session")
def printers_client(
    request: pytest.FixtureRequest, cups_server: Mock, inh_accounts_mock_users: dict
) -> Iterator[TestClient]:
    request.getfixturevalue("mock_inh_accounts_http")
    from pymongo import uri_parser

    from src.printers.config import settings

    uri = settings.mongo.uri.get_secret_value()
    old_database = uri_parser.parse_uri(uri)["database"]
    database = f"test-printers-{uuid4().hex}"
    uri = uri.replace(f"/{old_database}?", f"/{database}?") if old_database else uri.replace("/?", f"/{database}?")
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(settings, "mongo", MongoDatabaseSettings(uri=SecretStr(uri)))
        monkeypatch.setattr(cups, "Connection", lambda: cups_server)
        for actor, telegram_id in ((ACTOR, TELEGRAM_ID), (OTHER, 3002)):
            monkeypatch.setitem(
                inh_accounts_mock_users,
                actor,
                {
                    "id": actor,
                    "innopolis_info": {
                        "email": f"printer-{telegram_id}@innopolis.university",
                        "updated_at": "2026-01-01T00:00:00+00:00",
                    },
                    "telegram_info": {
                        "id": telegram_id,
                        "first_name": "Test",
                        "updated_at": "2026-01-01T00:00:00+00:00",
                    },
                },
            )
        from src.printers.app import app

        with TestClient(app) as client:
            try:
                yield client
            finally:
                assert client.portal is not None
                client.portal.call(app.state.beanie_store.client.drop_database, database)


@pytest.fixture
def printers_headers(make_service_token: MakeServiceToken) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_service_token('printers/bot', actor=ACTOR)}"}


@pytest.fixture(autouse=True)
def reset_cups(request: pytest.FixtureRequest, cups_server: Mock, make_service_token, monkeypatch) -> None:
    cups_server.reset_mock()
    cups_server.getJobAttributes.return_value = {
        "job-state": 5,
        "job-state-reasons": "job-printing",
        "job-billing": ACTOR,
    }
    if "printers_client" in request.fixturenames:
        client = request.getfixturevalue("printers_client")
        from src.accounts_runtime import get_accounts

        monkeypatch.setattr(get_accounts("printers-bot"), "api_key", SecretStr("inh_svc_printers-bot-test-only"))
        from src.printers.modules.printing.repository import printing_repository
        from src.printers.modules.scanning.repository import scanning_repository

        client.portal.call(printing_repository.close)
        client.portal.call(scanning_repository.close)
