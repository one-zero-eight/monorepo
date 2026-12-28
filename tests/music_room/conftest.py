import asyncio
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest_auth import MakeServiceToken

ACTOR = "507f1f77bcf86cd799439031"
OTHER = "507f1f77bcf86cd799439032"
REGISTERED_TELEGRAM_ID = 2001
"Telegram ID linked to the canonical Accounts actor in Music Room fixtures"


@contextmanager
def isolated_music_room_database() -> Generator[str]:
    from src.music_room.config import settings

    configured_url = make_url(settings.db_url.get_secret_value())
    database_name = f"music-room-test-{uuid4().hex}"
    database_url = configured_url.set(database=database_name).render_as_string(hide_password=False)
    admin_engine = create_async_engine(
        configured_url.set(database="postgres"), poolclass=NullPool, isolation_level="AUTOCOMMIT"
    )
    quoted_name = admin_engine.dialect.identifier_preparer.quote(database_name)

    async def create_database() -> None:
        async with admin_engine.connect() as connection:
            await connection.execute(text(f"CREATE DATABASE {quoted_name}"))

    async def drop_database() -> None:
        try:
            async with admin_engine.connect() as connection:
                await connection.execute(text(f"DROP DATABASE {quoted_name} WITH (FORCE)"))
        finally:
            await admin_engine.dispose()

    asyncio.run(create_database())
    try:
        migration_config = Config(Path(__file__).parents[2] / "src/music_room/alembic.ini")
        migration_config.attributes["sqlalchemy.url"] = database_url
        command.upgrade(migration_config, "head")
        yield database_url
    finally:
        asyncio.run(drop_database())


@pytest.fixture(scope="session")
def music_room_database_url() -> Iterator[str]:
    with isolated_music_room_database() as url:
        yield url


@pytest.fixture
def music_room_process_database_url() -> Iterator[str]:
    with isolated_music_room_database() as url:
        yield url


@pytest.fixture(scope="session")
def music_room_client(
    request: pytest.FixtureRequest, music_room_database_url: str, inh_accounts_mock_users: dict
) -> Iterator[TestClient]:
    request.getfixturevalue("mock_inh_accounts_http")

    from src.music_room.config import settings

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(settings, "db_url", SecretStr(music_room_database_url))
        for actor_id, telegram_id, source_id in (
            (ACTOR, REGISTERED_TELEGRAM_ID, "507f1f77bcf86cd799439011"),
            (OTHER, 2002, "507f1f77bcf86cd799439012"),
        ):
            source = inh_accounts_mock_users[source_id]
            monkeypatch.setitem(
                inh_accounts_mock_users,
                actor_id,
                {
                    **source,
                    "id": actor_id,
                    "telegram_info": {
                        "id": telegram_id,
                        "first_name": "Test",
                        "username": f"musician_{telegram_id}",
                        "updated_at": source["innopolis_info"]["updated_at"],
                    },
                },
            )
        from src.music_room.app import app

        with TestClient(app) as client:
            yield client


@pytest.fixture(autouse=True)
def clean_music_room_db(request: pytest.FixtureRequest):
    if "music_room_client" not in request.fixturenames:
        yield
        return

    client: TestClient = request.getfixturevalue("music_room_client")
    assert client.portal is not None

    async def clear_tables() -> None:
        async with client.app.state.sql_storage.engine.begin() as connection:
            await connection.execute(text("DELETE FROM booking"))
            await connection.execute(text('DELETE FROM "user"'))

    client.portal.call(clear_tables)
    yield


@pytest.fixture
def s2s_headers(make_service_token: MakeServiceToken) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_service_token('music-room/s2s')}"}


@pytest.fixture
def bot_headers(make_service_token: MakeServiceToken) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_service_token('music-room/bot')}"}


@pytest.fixture
def bot_user_headers(make_service_token: MakeServiceToken, inh_accounts_mock_users):
    def headers(telegram_id: int) -> dict[str, str]:
        actor = next(
            (
                uid
                for uid, account in inh_accounts_mock_users.items()
                if (account.get("telegram_info") or {}).get("id") == telegram_id
            ),
            None,
        )
        return {"Authorization": f"Bearer {make_service_token('music-room/bot', actor=actor)}"}

    return headers


@pytest.fixture
def registered_user(music_room_client: TestClient, bot_user_headers) -> dict:
    response = music_room_client.post(
        "/auth/registration",
        headers=bot_user_headers(REGISTERED_TELEGRAM_ID),
    )
    assert response.status_code == 200, response.text
    return response.json()
