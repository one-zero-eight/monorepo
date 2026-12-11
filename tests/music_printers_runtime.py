"""Subprocess test server: real applications, with only Accounts/Telegram/equipment replaced."""

import argparse
import asyncio
import datetime as dtm
import importlib
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import respx
import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("service", choices=("music_room", "music_room_bot", "printers"))
    parser.add_argument("--fd", type=int, required=True)
    parser.add_argument("--data", type=Path, required=True)
    args = parser.parse_args()
    data = json.loads(args.data.read_text())
    with (
        pytest.MonkeyPatch.context() as monkeypatch,
        respx.mock(assert_all_called=False, assert_all_mocked=True) as boundary,
    ):
        boundary.route(host="127.0.0.1").pass_through()
        for path in ("/users/by-telegram-id/1001", "/users/by-id/test-user-1"):
            boundary.get(f"https://accounts.test{path}").respond(200, json=data["accounts_user"])
        if args.service == "printers":
            import cups

            cups_server = Mock(spec=cups.Connection)
            cups_server.printFile.return_value = 42
            cups_server.getJobAttributes.return_value = {
                "job-state": 5,
                "job-state-reasons": "job-printing",
                "job-billing": "test-user-1",
            }
            monkeypatch.setattr(cups, "Connection", lambda: cups_server)
            scan_pdf = Path(data["scan_pdf"]).read_bytes()
            boundary.post("https://scanner.test/eSCL/ScanJobs").respond(
                201, headers={"Location": "/eSCL/ScanJobs/urn:uuid:process-test"}
            )
            boundary.get("https://scanner.test/eSCL/ScanJobs/urn:uuid:process-test/NextDocument").respond(
                200, content=scan_pdf
            )
            boundary.delete("https://scanner.test/eSCL/ScanJobs/urn:uuid:process-test").respond(200)
            from src.printers.app import app
        elif args.service == "music_room_bot":
            from src.music_room_bot.webserver import app

            events_path = Path(data["telegram_events"])

            async def record_message(chat_id: int, text: str) -> None:
                events = json.loads(await asyncio.to_thread(events_path.read_text))
                events.append({"chat_id": chat_id, "text": text})
                await asyncio.to_thread(events_path.write_text, json.dumps(events))

            app.state.bot = AsyncMock(send_message=AsyncMock(side_effect=record_message))
        else:
            from src.music_room.app import app

        fixed_now = dtm.datetime.fromisoformat(data["now"])

        class Clock(dtm.datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_now.astimezone(tz) if tz is not None else fixed_now.replace(tzinfo=None)

        if args.service in ("music_room", "music_room_bot"):
            module_name = "src.common_datetime"
            monkeypatch.setattr(
                importlib.import_module(module_name), "dtm", SimpleNamespace(datetime=Clock, timedelta=dtm.timedelta)
            )

        shutdown_path = Path(os.environ["MP_TEST_SHUTDOWN"])
        original_lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def observed_lifespan(application):
            async with original_lifespan(application):
                yield
            await asyncio.to_thread(shutdown_path.write_text, "clean shutdown")

        app.router.lifespan_context = observed_lifespan
        uvicorn.run(app, fd=args.fd, log_level="warning")


if __name__ == "__main__":
    if "SETTINGS_PATH" not in os.environ:
        raise RuntimeError("The test runner must supply isolated settings")
    main()
