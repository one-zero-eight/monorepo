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

from src.clients.printers import PrintingOptions, ScanningOptions
from src.common_datetime import moscow_now, moscow_today
from src.music_room.models import Booking, User
from src.music_room_bot.api_client import MusicRoomApi
from src.printers_bot.api_client import PrintersApi
from tests.conftest_runtime_settings import MUSIC_ROOM_API_KEY, MUSIC_ROOM_BOT_TOKEN, PRINTERS_BOT_TOKEN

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
                "accounts_user": inh_accounts_mock_users["test-user-1"],
                "scan_pdf": str(scan_path),
                "telegram_events": str(events_path),
            }
        )
    )
    settings_path = tmp_path / "settings.yaml"
    config = {
        "accounts": {"mock": True, "api_url": "https://accounts.test", "api_jwt_token": "test-only-token"},
        "music_room_service": {
            "db_url": music_room_process_database_url,
            "api_key": MUSIC_ROOM_API_KEY,
            "bot_token": MUSIC_ROOM_BOT_TOKEN,
            "bot_webhook_url": "http://127.0.0.1:1",
        },
        "music_room_bot_service": {"bot_token": MUSIC_ROOM_BOT_TOKEN},
        "printers_service": {
            "bot_token": PRINTERS_BOT_TOKEN,
            "mongo": {"uri": mongo_uri},
            "temp_dir": str(tmp_path / "printers"),
            "auto_crop_model_path": str(ROOT / "models/printers/fastvit_sa24_h_e_bifpn_256_fp32.onnx"),
            "printers_list": [{"cups_name": "test-printer", "display_name": "Test", "ipp": "printer.test:631"}],
            "scanners_list": [{"name": "test-scanner", "display_name": "Test", "escl": "https://scanner.test/eSCL"}],
        },
        "printers_bot_service": {"bot_token": PRINTERS_BOT_TOKEN},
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
            config["music_room_service"]["bot_webhook_url"] = webhook_url
            settings_path.write_text(yaml.safe_dump(config))
            music_url = processes.enter_context(app_process("music_room", settings_path, data_path))
            # A second API replica must not send the same startup reminder.
            processes.enter_context(app_process("music_room", settings_path, data_path))
            printer_url = processes.enter_context(app_process("printers", settings_path, data_path))

            async def workflows() -> None:
                music = MusicRoomApi(music_url, MUSIC_ROOM_BOT_TOKEN)
                printers = PrintersApi(printer_url, PRINTERS_BOT_TOKEN)
                try:
                    musician = await music.get_me(1001)
                    assert musician is not None and musician.email == "test-user-1@innopolis.university"
                    image = await music.get_image_schedule(moscow_today(), 1001)
                    assert image is not None and image.startswith(bytes.fromhex("89504e47"))
                    export = await music.export_users_as_bot()
                    assert export is not None and export[0].startswith(b"PK")
                    bookings = await music.get_user_bookings(1001)
                    assert bookings is not None and len(bookings) == 1
                    prepared = await printers.prepare_document(1001, "scan.pdf", io.BytesIO(scan_path.read_bytes()))
                    assert prepared.pages == 5
                    assert (await printers.get_prepared_document(1001, prepared.filename)).startswith(b"%PDF")
                    assert (
                        await printers.begin_job(
                            1001,
                            prepared.filename,
                            "test-printer",
                            PrintingOptions(copies="2", number_up="2", sides="two-sided-long-edge"),
                        )
                        == 42
                    )
                    assert (await printers.check_job(1001, 42)).job_state == 5
                    await printers.cancel_job(1001, 42)
                    scanner = (await printers.get_scanners_list(1001))[0]
                    scan_job = await printers.start_manual_scan(1001, scanner, ScanningOptions(crop="true"))
                    result = await printers.wait_and_merge_manual_scan(1001, scanner, scan_job, None)
                    assert result is not None and result.page_count == 5
                    with pymupdf.open(
                        stream=await printers.get_scanned_file(1001, result.filename), filetype="pdf"
                    ) as pdf:
                        assert len(pdf) == 5
                    await printers.delete_scanned_file(1001, result.filename)
                finally:
                    await music.aclose()
                    await printers.aclose()

            asyncio.run(workflows())
            events = json.loads(events_path.read_text())
            assert len(events) == 1, events
            assert events[0]["chat_id"] == 1001
            assert "Don't forget about your booking!" in events[0]["text"]
    finally:
        asyncio.run(cleanup())
    assert list((tmp_path / "printers").iterdir()) == []
