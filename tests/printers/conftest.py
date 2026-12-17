from collections.abc import Iterator
from unittest.mock import Mock
from uuid import uuid4

import cups
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from src.common_config import MongoDatabaseSettings
from tests.conftest_runtime_settings import PRINTERS_BOT_TOKEN


@pytest.fixture(scope="session")
def cups_server() -> Mock:
    server = Mock(spec=cups.Connection)
    server.printFile.return_value = 42
    server.getJobAttributes.return_value = {
        "job-state": 5,
        "job-state-reasons": "job-printing",
        "job-billing": "test-user-1",
    }
    return server


@pytest.fixture(scope="session")
def printers_client(request: pytest.FixtureRequest, cups_server: Mock) -> Iterator[TestClient]:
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
        from src.printers.app import app

        with TestClient(app) as client:
            try:
                yield client
            finally:
                assert client.portal is not None
                client.portal.call(app.state.beanie_store.client.drop_database, database)


@pytest.fixture
def printers_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer 1001:{PRINTERS_BOT_TOKEN}"}


@pytest.fixture(autouse=True)
def reset_cups(cups_server: Mock) -> None:
    cups_server.reset_mock()
