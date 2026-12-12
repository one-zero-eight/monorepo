import asyncio
import datetime as dtm
import importlib
import signal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["polling", "webserver", "signal", "startup"])
async def test_supervisor_stops_all_services_and_closes_resources(reason: str, monkeypatch: pytest.MonkeyPatch):
    entrypoint = importlib.import_module("src.music_room_bot.__main__")
    previous_signal_handler = signal.getsignal(signal.SIGTERM)
    observed = []

    class Server:
        def __init__(self, config):
            self.stopped = asyncio.Event()
            self.started = False

        @property
        def should_exit(self) -> bool:
            return self.stopped.is_set()

        @should_exit.setter
        def should_exit(self, value: bool) -> None:
            if value:
                self.stopped.set()

        async def serve(self) -> None:
            try:
                if reason == "startup":
                    return
                self.started = True
                if reason == "webserver":
                    return
                await self.stopped.wait()
            finally:
                observed.append("webserver-stopped")

    async def polling(api_client) -> None:
        assert api_client is api
        try:
            if reason == "polling":
                return
            if reason == "signal":
                handler = signal.getsignal(signal.SIGTERM)
                assert callable(handler)
                handler(signal.SIGTERM, None)
            await asyncio.Event().wait()
        finally:
            observed.append("polling-stopped")

    async def scheduler(api_client) -> None:
        assert api_client is api
        try:
            await asyncio.Event().wait()
        finally:
            observed.append("scheduler-stopped")

    storage, api, bot_session = AsyncMock(), object(), AsyncMock()
    monkeypatch.setattr(entrypoint, "NotificationServer", Server)
    monkeypatch.setattr(entrypoint, "app", SimpleNamespace(state=SimpleNamespace(api_client=api)))
    monkeypatch.setattr(entrypoint, "bot", SimpleNamespace(session=bot_session))
    monkeypatch.setattr(entrypoint, "dp", SimpleNamespace(storage=storage))
    monkeypatch.setattr(entrypoint, "run_polling", polling)
    monkeypatch.setattr(entrypoint, "run_receptionist_notifications", scheduler)
    monkeypatch.setattr(entrypoint.settings, "users", [1001])
    monkeypatch.setattr(entrypoint.settings, "notification_time", dtm.time(9))
    if reason == "startup":
        with pytest.raises(RuntimeError, match="Accounts startup"):
            await asyncio.wait_for(entrypoint.main(), timeout=2)
        assert observed == ["webserver-stopped"]
    else:
        await asyncio.wait_for(entrypoint.main(), timeout=2)
        assert sorted(observed) == ["polling-stopped", "scheduler-stopped", "webserver-stopped"]
    assert signal.getsignal(signal.SIGTERM) is previous_signal_handler
    storage.close.assert_awaited_once()
    bot_session.close.assert_awaited_once()
