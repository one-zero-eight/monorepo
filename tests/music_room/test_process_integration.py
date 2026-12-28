"""Exercise the APIs and notification webserver in separate OS processes, without polling."""

import asyncio
import datetime as dtm
import io
import json
import os
import signal
import socket
import subprocess  # noqa: S404 # launch fixed, local test servers
import sys
import time as tm
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import pymupdf
import pytest
import respx
import yaml
from pymongo import AsyncMongoClient
from sqlalchemy import delete, insert
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from src.auth.service_to_service import service_http
from src.clients.printers import PrintingOptions, ScanningOptions
from src.common_config import ServiceToServiceSettings
from src.common_datetime import moscow_now, moscow_today
from src.inh_accounts_sdk import InNoHassleAccounts
from src.music_room.models import Booking, User
from src.music_room_bot.api_client import MusicRoomApi
from src.printers_bot.api_client import PrintersApi
from tests.conftest_runtime_settings import MUSIC_ROOM_BOT_TOKEN, PRINTERS_BOT_TOKEN

ROOT = Path(__file__).parents[2]


@contextmanager
def app_process(service: str, settings_path: Path, data_path: Path):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        shutdown_path = settings_path.parent / f"{service}-{port}.shutdown"
        env = {
            **os.environ,
            "SETTINGS_PATH": str(settings_path),
            "PYTHONPATH": str(ROOT),
            "MP_TEST_SHUTDOWN": str(shutdown_path),
        }
        with (settings_path.parent / f"{service}-{port}.log").open("w+") as log:
            process = subprocess.Popen(  # noqa: S603 # fixed local script, no shell or production settings
                [
                    sys.executable,
                    str(ROOT / "tests/music_printers_runtime.py"),
                    service,
                    "--fd",
                    str(listener.fileno()),
                    "--data",
                    str(data_path),
                ],
                env=env,
                cwd=ROOT,
                pass_fds=(listener.fileno(),),
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            url = f"http://127.0.0.1:{port}"
            try:
                with httpx.Client(timeout=0.5) as client:
                    deadline = tm.monotonic() + 30
                    while True:
                        if process.poll() is not None or tm.monotonic() > deadline:
                            log.seek(0)
                            pytest.fail(f"{service} failed to start: {log.read()}")
                        try:
                            if client.get(f"{url}/openapi.json").status_code == 200:
                                break
                        except httpx.HTTPError:
                            pass
                        tm.sleep(0.05)
                yield url
            finally:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                    pytest.fail(f"{service} did not shut down cleanly")
                # Uvicorn re-raises SIGTERM after completing application shutdown.
                assert process.returncode in (0, -signal.SIGTERM)
                assert shutdown_path.read_text() == "clean shutdown"


def test_separate_process_workflows_and_single_notification_owner(
    tmp_path: Path,
    music_room_process_database_url: str,
    inh_accounts_mock_users: dict,
    internal_signing_key,
    make_internal_token,
    socket_enabled,
):
    from src.printers.config import settings as printer_settings

    mongo_database = f"test-printers-process-{uuid4().hex}"
    mongo_uri = printer_settings.mongo.uri.get_secret_value()
    mongo_base, mongo_query = mongo_uri.split("?", 1)
    mongo_uri = f"{mongo_base.rsplit('/', 1)[0]}/{mongo_database}?{mongo_query}"
    events_path = tmp_path / "telegram.json"
    events_path.write_text("[]")
    data_path = tmp_path / "boundaries.json"
    scan_path = ROOT / "tests/printers/fixtures/synthetic_scans.pdf"
    now = moscow_now().replace(hour=12, minute=0, second=0, microsecond=0)
    data_path.write_text(
        json.dumps(
            {
                "now": now.isoformat(),
                "accounts_user": {
                    **inh_accounts_mock_users["507f1f77bcf86cd799439050"],
                    "id": "507f1f77bcf86cd799439014",
                },
                "jwks": {"keys": [internal_signing_key.as_dict(private=False)]},
                "scan_pdf": str(scan_path),
                "telegram_events": str(events_path),
            }
        )
    )
    settings_path = tmp_path / "settings.yaml"
    accounts = {"api_url": "https://accounts.test"}
    config = {
        "environment": "testing",
        "music_room_service": {
            "accounts": accounts,
            "db_url": music_room_process_database_url,
            "music_room_bot_integration": {
                "api_url": "http://127.0.0.1:1",
                "local_token": make_internal_token("music-room-bot", scope="music-room-bot/s2s", act_sub="all"),
            },
        },
        "music_room_bot_service": {
            "accounts": {**accounts, "api_key": "inh_svc_music-bot-test-only"},
            "bot_token": MUSIC_ROOM_BOT_TOKEN,
        },
        "printers_service": {
            "accounts": accounts,
            "mongo": {"uri": mongo_uri},
            "temp_dir": str(tmp_path / "printers"),
            "auto_crop_model_path": str(ROOT / "models/printers/fastvit_sa24_h_e_bifpn_256_fp32.onnx"),
            "printers_list": [{"cups_name": "test-printer", "display_name": "Test", "ipp": "printer.test:631"}],
            "scanners_list": [{"name": "test-scanner", "display_name": "Test", "escl": "https://scanner.test/eSCL"}],
        },
        "printers_bot_service": {"accounts": accounts, "bot_token": PRINTERS_BOT_TOKEN},
    }
    settings_path.write_text(yaml.safe_dump(config))
    reminder_start = (now + dtm.timedelta(hours=1, seconds=30)).replace(tzinfo=None)
    engine = create_async_engine(music_room_process_database_url, poolclass=NullPool)

    async def seed_database() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(Booking))
            await connection.execute(delete(User))
            user_id = await connection.scalar(
                insert(User)
                .values(
                    telegram_id=1001,
                    email="test-user-1@innopolis.university",
                    name="Test Musician",
                    alias="test_musician",
                    status="free",
                    is_using_music_room=True,
                )
                .returning(User.id)
            )
            await connection.execute(
                insert(Booking).values(
                    user_id=user_id, time_start=reminder_start, time_end=reminder_start + dtm.timedelta(hours=1)
                )
            )

    async def cleanup() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(Booking))
            await connection.execute(delete(User))
        await engine.dispose()
        client = AsyncMongoClient(mongo_uri)
        try:
            await client.drop_database(mongo_database)
            assert mongo_database not in await client.list_database_names()
        finally:
            await client.close()

    asyncio.run(seed_database())
    try:
        with respx.mock(assert_all_mocked=True, assert_all_called=False) as local, ExitStack() as processes:
            local.route(host="127.0.0.1").pass_through()
            webhook_url = processes.enter_context(app_process("music_room_bot", settings_path, data_path))
            config["music_room_service"]["music_room_bot_integration"]["api_url"] = webhook_url
            settings_path.write_text(yaml.safe_dump(config))
            music_url = processes.enter_context(app_process("music_room", settings_path, data_path))
            # A second API replica must not send the same startup reminder.
            processes.enter_context(app_process("music_room", settings_path, data_path))
            printer_url = processes.enter_context(app_process("printers", settings_path, data_path))

            async def workflows() -> None:
                # The gateway is an external HTTP boundary here; the receiving applications still perform real
                # Ed25519/audience/issuer/policy verification in separate OS processes.
                async def forward(request: httpx.Request) -> httpx.Response:
                    music_request = request.url.path.startswith("/music-room/v0/")
                    audience = "music-room" if music_request else "printers"
                    target = music_url if music_request else printer_url
                    prefix = "/music-room/v0" if music_request else "/printers/v0"
                    actor = request.headers.get("X-Telegram-User-Id")
                    assert actor in (None, "1001")
                    token = make_internal_token(
                        audience,
                        scope="music-room/bot music-room/s2s" if music_request else "printers/bot",
                        act_sub="507f1f77bcf86cd799439014" if actor else "all",
                        **(
                            {
                                "email": "test-user-1@innopolis.university",
                                "telegram_id": 1001,
                                "name": "Test User One",
                                "telegram_username": "test_user_one",
                                "roles": ["student"],
                            }
                            if actor
                            else {}
                        ),
                    )
                    headers = {
                        name: value
                        for name, value in request.headers.items()
                        if name not in {"host", "authorization", "x-telegram-user-id", "x-innohassle-user-id", "cookie"}
                    }
                    headers["Authorization"] = "Bearer " + token
                    async with httpx.AsyncClient(timeout=10) as transport:
                        response = await transport.request(
                            request.method,
                            target + request.url.raw_path.decode().removeprefix(prefix),
                            headers=headers,
                            content=await request.aread(),
                        )
                    return httpx.Response(
                        response.status_code,
                        content=response.content,
                        headers={
                            name: value
                            for name, value in response.headers.items()
                            if name not in {"content-encoding", "content-length", "transfer-encoding"}
                        },
                    )

                local.route(host="api.innohassle.ru", path__startswith="/music-room/v0/").mock(side_effect=forward)
                local.route(host="api.innohassle.ru", path__startswith="/printers/v0/").mock(side_effect=forward)
                music_accounts = InNoHassleAccounts(
                    service_name="music-room-bot", environment="testing", api_key="inh_svc_music-bot-test-only"
                )
                printer_accounts = InNoHassleAccounts(
                    service_name="printers-bot", environment="testing", api_key="inh_svc_printers-bot-test-only"
                )
                async with (
                    service_http(music_accounts, ServiceToServiceSettings(), audience="music-room") as music_http,
                    service_http(printer_accounts, ServiceToServiceSettings(), audience="printers") as printers_http,
                ):
                    music_api = MusicRoomApi(music_http, str(music_http.base_url))
                    printers_api = PrintersApi(printers_http, str(printers_http.base_url))
                    music = music_api.for_user(1001)
                    printers = printers_api.for_user(1001)
                    musician = await music.get_me()
                    assert musician is not None and musician.email == "test-user-1@innopolis.university"
                    image = await music.get_image_schedule(moscow_today())
                    assert image is not None and image.startswith(bytes.fromhex("89504e47"))
                    export = await music_api.export_users_for_receptionists()
                    assert export is not None and export[0].startswith(b"PK")
                    bookings = await music.get_user_bookings()
                    assert bookings is not None and len(bookings) == 1
                    prepared = await printers.prepare_document("scan.pdf", io.BytesIO(scan_path.read_bytes()))
                    assert prepared.pages == 5
                    assert (await printers.get_prepared_document(prepared.filename)).startswith(b"%PDF")
                    assert (
                        await printers.begin_job(
                            prepared.filename,
                            "test-printer",
                            PrintingOptions(copies="2", number_up="2", sides="two-sided-long-edge"),
                        )
                        == 42
                    )
                    assert (await printers.check_job(42)).job_state == 5
                    await printers.cancel_job(42)
                    scanner = (await printers.get_scanners_list())[0]
                    scan_job = await printers.start_manual_scan(scanner, ScanningOptions(crop="true"))
                    result = await printers.wait_and_merge_manual_scan(scanner, scan_job, None)
                    assert result is not None and result.page_count == 5
                    with pymupdf.open(stream=await printers.get_scanned_file(result.filename), filetype="pdf") as pdf:
                        assert len(pdf) == 5
                    await printers.delete_scanned_file(result.filename)

            asyncio.run(workflows())
            events = json.loads(events_path.read_text())
            assert len(events) == 1, events
            assert events[0]["chat_id"] == 1001
            assert "Don't forget about your booking!" in events[0]["text"]
    finally:
        asyncio.run(cleanup())
    assert list((tmp_path / "printers").iterdir()) == []
