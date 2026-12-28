import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import create_async_engine

from src.schedule.modules.schedule_assistant.client import ScheduleAssistantClient
from tests import conftest_runtime_settings
from tests.conftest_auth import MakeServiceToken
from tests.conftest_runtime_settings import SUITE_POSTGRES_NETLOC
from tests.schedule.constants import SAMPLE_EVENT_GROUP, SAMPLE_TAG


async def _ensure_postgres_database(admin_dsn: str, database_name: str) -> None:
    engine = create_async_engine(admin_dsn, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            exists = await conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": database_name},
            )
            if not exists:
                await conn.execute(text(f'CREATE DATABASE "{database_name}"'))
    finally:
        await engine.dispose()


async def _drop_postgres_database(admin_dsn: str, database_name: str) -> None:
    engine = create_async_engine(admin_dsn, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(f'DROP DATABASE "{database_name}" WITH (FORCE)'))
    finally:
        await engine.dispose()


def _upgrade_schedule_schema(connection: Connection) -> None:
    config = Config(Path(__file__).parents[2] / "src/schedule/alembic.ini")
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


@pytest.fixture(scope="session")
def schedule_client(request: pytest.FixtureRequest) -> Iterator[TestClient]:
    request.getfixturevalue("mock_inh_accounts_http")

    from src.schedule.config import settings
    from src.schedule.storage import SQLAlchemyStorage

    database_name = conftest_runtime_settings.schedule_test_database_name()
    admin_dsn = f"postgresql+psycopg://postgres:test@{SUITE_POSTGRES_NETLOC}/postgres"

    async def prepare_schema() -> None:
        settings.predefined_dir.mkdir(parents=True, exist_ok=True)
        storage = SQLAlchemyStorage.from_url(settings.db_url.get_secret_value())
        try:
            async with storage.engine.begin() as conn:
                await conn.run_sync(_upgrade_schedule_schema)
        finally:
            await storage.close_connection()

    asyncio.run(_ensure_postgres_database(admin_dsn, database_name))
    try:
        asyncio.run(prepare_schema())

        from src.schedule import app as schedule_app

        with TestClient(schedule_app.app) as client:
            yield client
    finally:
        asyncio.run(_drop_postgres_database(admin_dsn, database_name))


@pytest.fixture
def schedule_portal(schedule_client: TestClient):
    assert schedule_client.portal is not None
    return schedule_client.portal


@pytest.fixture
def schedule_assistant(
    schedule_client: TestClient, schedule_portal, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ScheduleAssistantClient]:
    from src.auth.service_to_service import service_http
    from src.clients.schedule_assistant import ScheduleAssistantClient as GeneratedClient
    from src.schedule.config import settings

    state = schedule_client.app.state
    client = service_http(state.inh_accounts, settings.schedule_assistant_integration, audience="schedule-assistant")
    with schedule_portal.wrap_async_context_manager(client) as http:
        assistant = ScheduleAssistantClient(GeneratedClient(http, str(http.base_url)))
        monkeypatch.setattr(state, "schedule_assistant", assistant)
        yield assistant


@pytest.fixture(scope="session")
def parser_headers(make_service_token: MakeServiceToken) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_service_token('schedule/import-schedule')}"}


async def _truncate_schedule_tables(storage) -> None:
    from src.schedule.models import Base

    table_names = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
    if not table_names:
        return
    async with storage.engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {table_names} RESTART IDENTITY CASCADE"))


def _reset_predefined_storage() -> None:
    from src.schedule.modules.predefined.storage import JsonPredefinedUsers
    from src.schedule.modules.predefined.utils import setup_predefined_data_from_object

    setup_predefined_data_from_object(JsonPredefinedUsers())


@pytest.fixture(autouse=True)
def clean_schedule_db(request: pytest.FixtureRequest):
    if "schedule_client" not in request.fixturenames:
        yield
        return

    client: TestClient = request.getfixturevalue("schedule_client")
    client.get("/openapi.json")
    assert client.portal is not None
    client.portal.call(_truncate_schedule_tables, client.app.state.sql_storage)
    _reset_predefined_storage()
    yield


def create_tag(
    schedule_client: TestClient,
    parser_headers: dict[str, str],
    **overrides: Any,
) -> dict[str, Any]:
    tag = {**SAMPLE_TAG, **overrides}
    response = schedule_client.post(
        "/tags/batch-create-or-read",
        json={"tags": [tag]},
        headers=parser_headers,
    )
    assert response.status_code == 200
    return response.json()["tags"][0]


def create_event_group(
    schedule_client: TestClient,
    parser_headers: dict[str, str],
    **overrides: Any,
) -> dict[str, Any]:
    group = {**SAMPLE_EVENT_GROUP, **overrides}
    response = schedule_client.post("/event-groups/", json=group, headers=parser_headers)
    assert response.status_code == 201
    return response.json()
