"""Wait on suite Mongo/MinIO; point ``load_root_settings`` at suite-sized ``Settings``."""

import datetime as dtm
import os
import tempfile
import time as tm
from pathlib import Path
from uuid import uuid4

import pytest
import urllib3
from joserfc import jwt
from joserfc.jwk import OKPKey
from minio import Minio
from minio.error import MinioException
from pydantic import SecretStr
from pymongo import MongoClient
from pymongo.errors import PyMongoError, ServerSelectionTimeoutError
from urllib3.exceptions import HTTPError

from src.board_games.config_schema import BoardGamesMinioSettings, BoardGamesSettings
from src.clubs.config_schema import ClubsSettings
from src.common_config import (
    AccountsSettings,
    Environment,
    MinioSettings,
    MongoDatabaseSettings,
    OptionalServiceToServiceSettings,
    ServiceToServiceSettings,
)
from src.config_root_schema import MetricsSettings, Settings
from src.events.config_schema import EventsSettings
from src.forms.config_schema import FormsSettings, LinksSettings
from src.guard.config_schema import GuardSettings
from src.maps.config_schema import MapsSettings
from src.music_room.config_schema import MusicRoomServiceSettings
from src.music_room_bot.config_schema import MusicRoomBotSettings
from src.printers.config_schema import Printer, PrintersSettings, Scanner
from src.printers_bot.config_schema import PrintersBotSettings
from src.room_booking.config_schema import BmpExchange, Exchange, RoomBookingSettings
from src.schedule.config_schema import ScheduleSettings, SportSettings
from src.schedule_assistant.config_schema import (
    ScheduleAssistantSettings,
)
from src.student_affairs.config_schema import OmnideskSettings, StudentAffairsSettings
from src.tabletennis.config_schema import TabletennisSettings
from src.timer.config_schema import TimerSettings
from src.when2meet.config_schema import When2MeetSettings
from tests.metrics import METRICS_API_KEY

# Host ports for docker-compose.test.yaml and CI service containers; override via SUITE_* env.
SUITE_MONGO_NETLOC = os.environ.get("SUITE_MONGO_NETLOC", "127.0.0.1:37017")
SUITE_MONGO_USER = os.environ.get("SUITE_MONGO_USER", "test")
SUITE_MONGO_AUTH = os.environ.get("SUITE_MONGO_AUTH", "test")
SUITE_MINIO_ENDPOINT = os.environ.get("SUITE_MINIO_ENDPOINT", "127.0.0.1:19000")
SUITE_MINIO_ACCESS_KEY = os.environ.get("SUITE_MINIO_ACCESS_KEY", "test")
SUITE_MINIO_KEY = os.environ.get("SUITE_MINIO_KEY", "testsecret")
SUITE_POSTGRES_NETLOC = os.environ.get("SUITE_POSTGRES_NETLOC", "127.0.0.1:35432")

MUSIC_ROOM_API_KEY = "test-music-room-api-key"
MUSIC_ROOM_BOT_TOKEN = "123456789:music-room-test-token"  # noqa: S105 # test-only token
PRINTERS_BOT_TOKEN = "987654321:printers-test-token"  # noqa: S105 # test-only token
TEST_INTERNAL_SIGNING_KEY = OKPKey.generate_key("Ed25519", {"kid": "test-internal"})
TEST_RUN_ID = uuid4().hex[:12]
"Assigned before collection so early settings imports and late service fixtures agree."


def is_xdist_worker() -> bool:
    return os.environ.get("PYTEST_XDIST_WORKER") is not None


def get_worker_id() -> str:
    return os.environ.get("PYTEST_XDIST_WORKER", "master")


def timer_test_database_name() -> str:
    return f"worker-{get_worker_id()}-timer"


def schedule_test_database_name() -> str:
    return f"worker-{get_worker_id()}-schedule-{TEST_RUN_ID}"


def schedule_test_predefined_dir() -> Path:
    return Path(tempfile.gettempdir()) / f"worker-{get_worker_id()}-schedule-predefined-{TEST_RUN_ID}"


def schedule_assistant_test_database_name() -> str:
    return f"worker-{get_worker_id()}-sa-{TEST_RUN_ID}"


def music_room_test_database_name() -> str:
    return f"worker-{get_worker_id()}-music-room"


def printers_test_temp_dir() -> Path:
    return Path(tempfile.gettempdir()) / f"worker-{get_worker_id()}-printers"


def load_root_settings() -> Settings:
    mongo_uri = f"mongodb://{SUITE_MONGO_USER}:{SUITE_MONGO_AUTH}@{SUITE_MONGO_NETLOC}/worker-{get_worker_id()}-<service_name>?authSource=admin&replicaSet=rs0&directConnection=true"
    minio_bucket = f"worker-{get_worker_id()}-<service_name>"

    def local_s2s_token(audience: str) -> SecretStr:
        from scripts.generate_local_internal_token import service_claims

        now = dtm.datetime.now(dtm.UTC)
        return SecretStr(
            jwt.encode(
                {"alg": "Ed25519", "kid": TEST_INTERNAL_SIGNING_KEY.kid},
                {
                    **service_claims(sub="local-test-caller", scope=f"{audience}/s2s", act_sub="all"),
                    "aud": audience,
                    "iss": "innohassle-internal-dev",
                    "iat": now,
                    "exp": now + dtm.timedelta(hours=1),
                },
                TEST_INTERNAL_SIGNING_KEY,
                algorithms=["Ed25519"],
            )
        )

    def accounts() -> AccountsSettings:
        return AccountsSettings(api_key=SecretStr("test-token"))

    return Settings(
        environment=Environment.TESTING,
        metrics=MetricsSettings(api_key=SecretStr(METRICS_API_KEY)),
        maps_service=MapsSettings(accounts=accounts()),
        clubs_service=ClubsSettings(
            accounts=accounts(),
            superadmin_emails=["admin@innopolis.university"],
            mongo=MongoDatabaseSettings(
                uri=SecretStr(mongo_uri.replace("<service_name>", "clubs")),
            ),
            minio=MinioSettings(
                endpoint=SUITE_MINIO_ENDPOINT,
                access_key=SUITE_MINIO_ACCESS_KEY,
                secret_key=SecretStr(SUITE_MINIO_KEY),
                bucket=minio_bucket.replace("<service_name>", "clubs"),
            ),
        ),
        events_service=EventsSettings(
            accounts=accounts(),
            mongo=MongoDatabaseSettings(
                uri=SecretStr(mongo_uri.replace("<service_name>", "events")),
            ),
            minio=MinioSettings(
                endpoint=SUITE_MINIO_ENDPOINT,
                access_key=SUITE_MINIO_ACCESS_KEY,
                secret_key=SecretStr(SUITE_MINIO_KEY),
                bucket=minio_bucket.replace("<service_name>", "events"),
            ),
            event_manager_emails=["test-user-1@innopolis.university"],
            moderator_emails=["admin@innopolis.university"],
            club_moderator_emails=["club-moderator@innopolis.university"],
            clubs_integration=ServiceToServiceSettings(
                api_url="https://clubs.test/api/v0", local_token=local_s2s_token("clubs")
            ),
        ),
        student_affairs_service=StudentAffairsSettings(
            accounts=accounts(),
            omnidesk=OmnideskSettings(jwt_marker=SecretStr("test-marker-0123456789abcdef")),
        ),
        board_games_service=BoardGamesSettings(
            accounts=accounts(),
            superadmin_emails=["admin@innopolis.university"],
            mongo=MongoDatabaseSettings(
                uri=SecretStr(mongo_uri.replace("<service_name>", "board_games")),
            ),
            minio=BoardGamesMinioSettings(
                endpoint=SUITE_MINIO_ENDPOINT,
                access_key=SUITE_MINIO_ACCESS_KEY,
                secret_key=SecretStr(SUITE_MINIO_KEY),
                bucket=minio_bucket.replace("<service_name>", "board-games"),
            ),
        ),
        timer_service=TimerSettings(
            accounts=accounts(),
            db_url=SecretStr(
                f"postgresql+psycopg://postgres:test@{SUITE_POSTGRES_NETLOC}/{timer_test_database_name()}"
            ),
        ),
        when2meet_service=When2MeetSettings(
            accounts=accounts(),
            app_root_path="/api/v0",
            mongo=MongoDatabaseSettings(
                uri=SecretStr(mongo_uri.replace("<service_name>", "when2meet")),
            ),
            room_booking_integration=OptionalServiceToServiceSettings(
                local_token=local_s2s_token("room-booking"),
                api_url="https://room-booking.test/api/v0",
            ),
        ),
        tabletennis_service=TabletennisSettings(
            accounts=accounts(),
            mongo=MongoDatabaseSettings(
                uri=SecretStr(mongo_uri.replace("<service_name>", "tabletennis")),
            ),
        ),
        guard_service=GuardSettings(
            accounts=accounts(),
            mongo=MongoDatabaseSettings(
                uri=SecretStr(mongo_uri.replace("<service_name>", "guard")),
            ),
        ),
        forms_service=FormsSettings(
            accounts=accounts(),
            mongo=MongoDatabaseSettings(
                uri=SecretStr(mongo_uri.replace("<service_name>", "forms")),
            ),
            links=LinksSettings(signature_secret=SecretStr("test-secret")),
        ),
        room_booking_service=RoomBookingSettings(
            accounts=accounts(),
            exchange=Exchange(
                username="test@innopolis.ru",
                password=SecretStr("test-password"),
                bmp=BmpExchange(
                    username="bmp-test@innopolis.ru",
                    password=SecretStr("bmp-test-password"),
                ),
            ),
        ),
        schedule_service=ScheduleSettings(
            music_room_integration=OptionalServiceToServiceSettings(
                api_url="https://music-room.test/v0", local_token=SecretStr("local-test-token")
            ),
            events_integration=OptionalServiceToServiceSettings(
                api_url="https://events.test", local_token=SecretStr("local-test-token")
            ),
            room_booking_integration=OptionalServiceToServiceSettings(
                api_url="https://booking.test/prefix/v0", local_token=SecretStr("local-test-token")
            ),
            schedule_assistant_integration=OptionalServiceToServiceSettings(
                api_url="https://assistant.test", local_token=SecretStr("local-test-token"), enabled=False
            ),
            sport_integration=SportSettings(api_url="https://sport.test/api/v3"),
            accounts=accounts(),
            app_root_path="/schedule/v0",
            db_url=SecretStr(
                f"postgresql+psycopg://postgres:test@{SUITE_POSTGRES_NETLOC}/{schedule_test_database_name()}"
            ),
            predefined_dir=schedule_test_predefined_dir(),
        ),
        schedule_assistant_service=ScheduleAssistantSettings(
            accounts=accounts(),
            app_root_path="/schedule-assistant/v0",
            db_url=SecretStr(
                f"postgresql+psycopg://postgres:test@{SUITE_POSTGRES_NETLOC}/{schedule_assistant_test_database_name()}"
            ),
        ),
        music_room_service=MusicRoomServiceSettings(
            accounts=accounts(),
            db_url=SecretStr(
                f"postgresql+psycopg://postgres:test@{SUITE_POSTGRES_NETLOC}/{music_room_test_database_name()}"
            ),
            music_room_bot_integration=ServiceToServiceSettings(
                api_url="https://music-room-bot.test", local_token=local_s2s_token("music-room-bot")
            ),
        ),
        music_room_bot_service=MusicRoomBotSettings(
            accounts=accounts(),
            bot_token=SecretStr(MUSIC_ROOM_BOT_TOKEN),
            music_room_integration=ServiceToServiceSettings(api_url="https://music-room.test"),
            mongo=MongoDatabaseSettings(uri=SecretStr(mongo_uri.replace("<service_name>", "music-room-bot"))),
            fsm_database_name=f"worker-{get_worker_id()}-music-room-bot",
        ),
        printers_service=PrintersSettings(
            accounts=accounts(),
            mongo=MongoDatabaseSettings(uri=SecretStr(mongo_uri.replace("<service_name>", "printers"))),
            printers_list=[Printer(display_name="Test printer", cups_name="test-printer", ipp="printer.test:631")],
            scanners_list=[Scanner(display_name="Test scanner", name="test-scanner", escl="https://scanner.test/eSCL")],
            temp_dir=printers_test_temp_dir(),
        ),
        printers_bot_service=PrintersBotSettings(
            accounts=accounts(),
            bot_token=SecretStr(PRINTERS_BOT_TOKEN),
            printers_integration=ServiceToServiceSettings(api_url="https://printers.test"),
            mongo=MongoDatabaseSettings(uri=SecretStr(mongo_uri.replace("<service_name>", "printers-bot"))),
            fsm_database_name=f"worker-{get_worker_id()}-printers-bot",
        ),
    )


def _wait_mongo_ready(uri: str, timeout_s: float = 1) -> None:
    client = MongoClient(uri, serverSelectionTimeoutMS=int(timeout_s * 1000))
    try:
        hello = client.admin.command("hello")
        if hello.get("setName") != "rs0" or not hello.get("isWritablePrimary"):
            raise ServerSelectionTimeoutError("Test MongoDB must be a writable primary in replica set rs0")
    finally:
        client.close()


def _wait_postgres_ready(dsn: str, timeout_s: float = 1) -> None:
    import asyncio

    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def ping() -> None:
        engine = create_async_engine(dsn)
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        finally:
            await engine.dispose()

    asyncio.run(ping())


def _wait_minio_ready(timeout_s: float = 1) -> None:
    http = urllib3.PoolManager(timeout=urllib3.Timeout(connect=timeout_s, read=timeout_s))
    mc = Minio(
        endpoint=SUITE_MINIO_ENDPOINT,
        access_key=SUITE_MINIO_ACCESS_KEY,
        secret_key=SUITE_MINIO_KEY,
        secure=False,
        http_client=http,
    )
    mc.list_buckets()


suite_timings_stash_key: pytest.StashKey[dict[str, float]] = pytest.StashKey()
suite_monkeypatch_stash_key: pytest.StashKey[pytest.MonkeyPatch] = pytest.StashKey()


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    if getattr(config.option, "collectonly", False):
        return

    if not is_xdist_worker():  # Run only on master worker
        timings: dict[str, float] = {}
        config.stash[suite_timings_stash_key] = timings

        t_suite = tm.perf_counter()

        t0 = tm.perf_counter()
        try:
            _wait_minio_ready()
        except (MinioException, HTTPError, OSError) as exc:
            pytest.exit(
                f"MinIO not ready, run it with `docker compose -f docker-compose.test.yaml up --wait` and try again:\n{exc}",
                returncode=1,
            )
        timings["infra.minio_wait_ready_s"] = tm.perf_counter() - t0

        t0 = tm.perf_counter()
        try:
            _wait_mongo_ready(
                f"mongodb://{SUITE_MONGO_USER}:{SUITE_MONGO_AUTH}@{SUITE_MONGO_NETLOC}/admin?authSource=admin&replicaSet=rs0&directConnection=true"
            )
        except PyMongoError as exc:
            pytest.exit(
                f"MongoDB not ready, run it with `docker compose -f docker-compose.test.yaml up --wait` and try again:\n{exc}",
                returncode=1,
            )
        timings["infra.mongo_wait_ready_s"] = tm.perf_counter() - t0

        t0 = tm.perf_counter()
        from sqlalchemy.exc import SQLAlchemyError

        try:
            _wait_postgres_ready(f"postgresql+psycopg://postgres:test@{SUITE_POSTGRES_NETLOC}/postgres")
        except (OSError, SQLAlchemyError) as exc:
            pytest.exit(
                f"PostgreSQL not ready, run it with `docker compose -f docker-compose.test.yaml up --wait` and try again:\n{exc}",
                returncode=1,
            )
        timings["infra.postgres_wait_ready_s"] = tm.perf_counter() - t0

        timings["infra.total_start_s"] = tm.perf_counter() - t_suite

    mp = pytest.MonkeyPatch()

    import src.config_root_schema

    mp.setattr(src.config_root_schema, "load_root_settings", load_root_settings)
    config.stash[suite_monkeypatch_stash_key] = mp


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config: pytest.Config) -> None:
    mp = config.stash.get(suite_monkeypatch_stash_key, None)
    if mp is not None:
        mp.undo()
        del config.stash[suite_monkeypatch_stash_key]


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter, exitstatus: int, config: pytest.Config) -> None:
    timings = config.stash.get(suite_timings_stash_key, None)
    if not timings:
        return
    terminalreporter.write_line("")
    terminalreporter.write_line("Infrastructure startup")
    for key in timings:
        terminalreporter.write_line(f"{timings[key]:.3f}s {key}")
