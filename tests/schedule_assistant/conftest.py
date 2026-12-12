"""Schedule Assistant tests: patched settings without full suite infra."""

import asyncio
import datetime as dtm
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests import conftest_runtime_settings
from tests.conftest_auth import MakeServiceToken
from tests.conftest_runtime_settings import SUITE_POSTGRES_NETLOC
from tests.schedule_assistant.terms import TERM_ID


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


def _schedule_assistant_admin_dsn() -> str:
    return f"postgresql+psycopg://postgres:test@{SUITE_POSTGRES_NETLOC}/postgres"


def schedule_assistant_db_url() -> str:
    return f"postgresql+psycopg://postgres:test@{SUITE_POSTGRES_NETLOC}/{conftest_runtime_settings.schedule_assistant_test_database_name()}"


def _prepare_schedule_assistant_schema() -> None:
    from src.schedule_assistant.storage import get_engine

    engine = get_engine()
    with engine.begin() as connection:
        config = Config(Path(__file__).parents[2] / "src/schedule_assistant/alembic.ini")
        config.attributes["connection"] = connection
        command.upgrade(config, "head")


async def _truncate_schedule_assistant_tables() -> None:
    import src.schedule_assistant.models  # noqa: F401
    from src.schedule_assistant.models import Base
    from src.schedule_assistant.storage import get_engine

    table_names = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
    if not table_names:
        return
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {table_names} RESTART IDENTITY CASCADE"))


async def _drop_postgres_database(admin_dsn: str, database_name: str) -> None:
    engine = create_async_engine(admin_dsn, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(f'DROP DATABASE "{database_name}" WITH (FORCE)'))
    finally:
        await engine.dispose()


@pytest.fixture(scope="session")
def schedule_assistant_postgres() -> Iterator[None]:
    from src.schedule_assistant.storage import clear_engine_cache, get_engine

    database_name = conftest_runtime_settings.schedule_assistant_test_database_name()
    asyncio.run(_ensure_postgres_database(_schedule_assistant_admin_dsn(), database_name))
    clear_engine_cache()
    try:
        _prepare_schedule_assistant_schema()
        yield
    finally:
        get_engine().dispose()
        clear_engine_cache()
        asyncio.run(_drop_postgres_database(_schedule_assistant_admin_dsn(), database_name))


class _CommittingRepoProxy:
    """Open a short-lived session per call and commit so HTTP requests see writes."""

    def __init__(self, repo_cls, *repo_args):
        self._repo_cls = repo_cls
        self._repo_args = repo_args

    def __getattr__(self, name: str):
        from src.schedule_assistant.storage import open_session

        def call(*args, **kwargs):
            with open_session() as session:
                repo = self._repo_cls(session, *self._repo_args)
                result = getattr(repo, name)(*args, **kwargs)
                session.commit()
                return result

        return call


def _create_published_test_term() -> None:
    from src.schedule_assistant.modules.terms.repository import TermRepository
    from src.schedule_assistant.modules.terms.schemas import TermCreate, TermStatus
    from src.schedule_assistant.storage import open_session

    with open_session() as session:
        TermRepository(session).create(
            TermCreate(
                id=TERM_ID,
                name="Test term",
                semester={"start_date": dtm.date(2026, 1, 1), "end_date": dtm.date(2026, 12, 31)},
                status=TermStatus.PUBLISHED,
            )
        )
        session.commit()


@pytest.fixture
def schedule_assistant_repo(schedule_assistant_postgres: None):
    """Config repository of the published test term `TERM_ID`, created with a placeholder name and dates."""
    from src.schedule_assistant.modules.schedule_config.repository import ScheduleConfigRepository

    asyncio.run(_truncate_schedule_assistant_tables())
    _create_published_test_term()
    return _CommittingRepoProxy(ScheduleConfigRepository, TERM_ID)


@pytest.fixture
def schedule_config_repo(schedule_assistant_repo):
    return schedule_assistant_repo


@pytest.fixture
def schedule_data_repo(schedule_assistant_repo):
    return schedule_assistant_repo


@pytest.fixture
def issues_repo(schedule_assistant_repo):
    return schedule_assistant_repo


@pytest.fixture
def bookings_repo(schedule_assistant_repo):
    return schedule_assistant_repo


@pytest.fixture
def preference_invite_repo(schedule_assistant_repo):
    from src.schedule_assistant.modules.instructor_preferences.repository import PreferenceInviteRepository

    return _CommittingRepoProxy(PreferenceInviteRepository)


@pytest.fixture
def distribution_upload_repo(schedule_assistant_repo):
    from src.schedule_assistant.modules.distributions.repository import DistributionUploadRepository

    return _CommittingRepoProxy(DistributionUploadRepository, TERM_ID)


@pytest.fixture(scope="session")
def schedule_assistant_client(request: pytest.FixtureRequest) -> Iterator[TestClient]:
    request.getfixturevalue("mock_inh_accounts_http")
    request.getfixturevalue("schedule_assistant_postgres")
    from src.schedule_assistant.app import app

    with TestClient(app) as client:
        yield client


@pytest.fixture(scope="function")
def fastapi_app(schedule_assistant_postgres: None) -> FastAPI:
    from src.accounts_runtime import get_accounts
    from src.schedule_assistant.app import app
    from src.schedule_assistant.storage import get_engine, get_session_factory

    # Reuse the session-scoped engine and scoped SDK; only refresh app.state bindings.
    app.state.inh_accounts = get_accounts("schedule-assistant")
    app.state.engine = get_engine()
    app.state.sessionmaker = get_session_factory()
    return app


@pytest_asyncio.fixture(scope="function")
async def fastapi_test_client(
    fastapi_app: FastAPI,
) -> AsyncGenerator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=fastapi_app), base_url="http://test") as client:
        yield client


@pytest_asyncio.fixture(scope="function")
async def inh_accounts_key_set(fastapi_app: FastAPI) -> None:
    from src.accounts_runtime import get_accounts

    await get_accounts("schedule-assistant").update_key_set()


@pytest.fixture(scope="function")
def service_headers(inh_accounts_key_set: None, make_service_token: MakeServiceToken) -> dict[str, str]:
    return {"Authorization": f"Bearer {make_service_token('schedule-assistant/s2s')}"}


@pytest_asyncio.fixture(scope="function")
async def authenticated_client(fastapi_app: FastAPI) -> AsyncGenerator[AsyncClient]:
    # Import after pytest_configure patches load_root_settings (suite isolation).
    from src.auth import UserClaims
    from src.dependencies import current_user

    async def fake_current_user() -> UserClaims:
        return UserClaims(uid="123", email="test@test.com")

    fastapi_app.dependency_overrides[current_user] = fake_current_user

    async with AsyncClient(transport=ASGITransport(app=fastapi_app), base_url="http://test") as client:
        yield client

    fastapi_app.dependency_overrides.pop(current_user)


@pytest.fixture(scope="function")
def mock_booking_client():
    from src.schedule_assistant.modules.bookings.client import BookingDTO, RoomDTO

    mock_client = AsyncMock()

    bookings = [
        {
            "room_id": "test_room_1",
            "event_id": "event_1",
            "title": "Test Booking 1",
            "start": "2025-01-01T09:00:00Z",
            "end": "2025-01-01T10:00:00Z",
        },
        {
            "room_id": "test_room_2",
            "event_id": "event_2",
            "title": "Test Booking 2",
            "start": "2025-01-01T11:00:00Z",
            "end": "2025-01-01T12:00:00Z",
        },
    ]

    mock_client.get_all_bookings.return_value = [BookingDTO.model_validate(booking) for booking in bookings]
    mock_client.get_room_bookings.return_value = [BookingDTO.model_validate(booking) for booking in bookings[:1]]

    mock_client.get_rooms.return_value = [
        RoomDTO(
            id="test_room_1",
            title="Test Room 1",
            short_name="TR1",
            my_uni_id=101,
            capacity=25,
            access_level="yellow",
            restrict_daytime=False,
        ),
        RoomDTO(
            id="test_room_2",
            title="Test Room 2",
            short_name="TR2",
            my_uni_id=102,
            capacity=50,
            access_level="red",
            restrict_daytime=True,
        ),
    ]
    mock_client.get_auto_bookings.return_value = []

    with (
        patch("src.schedule_assistant.modules.bookings.client.booking_client", mock_client),
        patch("src.schedule_assistant.modules.bookings.service.booking_client", mock_client),
        patch("src.schedule_assistant.modules.bookings.jobs.booking_client", mock_client),
    ):
        yield mock_client


@pytest.fixture
def during_seeded_term(monkeypatch: pytest.MonkeyPatch) -> None:
    """Freeze "today" for term filters inside the summer 2026 period that most seeded configs use."""
    monkeypatch.setattr(
        "src.schedule_assistant.dependencies.utcnow",
        lambda: dtm.datetime(2026, 7, 1, 9, 0, tzinfo=dtm.UTC),
    )
