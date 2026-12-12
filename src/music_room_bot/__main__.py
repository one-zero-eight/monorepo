import asyncio
import os
import signal
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]

os.chdir(BASE_DIR)

import uvicorn  # noqa: E402

from src.music_room_bot.api_client import api_client  # noqa: E402
from src.music_room_bot.app import bot, dp, run_polling, run_receptionist_notifications  # noqa: E402
from src.music_room_bot.config import settings  # noqa: E402
from src.music_room_bot.webserver import app  # noqa: E402


class NotificationServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self) -> Generator[None]:
        # The supervisor owns signals for polling, HTTP and the weekly scheduler together.
        yield


async def run_after_server_start(server: uvicorn.Server, job: Callable[[], Awaitable[None]]) -> None:
    # The HTTP lifespan owns the process Accounts client. Do not handle bot updates before it is ready.
    while not server.started:
        await asyncio.sleep(0.01)
    await job()


async def main() -> None:
    app.state.bot = bot
    server = NotificationServer(
        uvicorn.Config(
            app,
            host="0.0.0.0",  # noqa: S104 # the Music Room API calls the bot inside the Docker network
            port=settings.webserver_port,
            use_colors=True,
            proxy_headers=True,
            forwarded_allow_ips="*",
            timeout_graceful_shutdown=5,
        )
    )
    stopped = asyncio.Event()
    previous_handlers = {sig: signal.signal(sig, lambda *_: stopped.set()) for sig in (signal.SIGINT, signal.SIGTERM)}
    server_task = asyncio.create_task(server.serve(), name="webserver")
    tasks = [
        asyncio.create_task(run_after_server_start(server, run_polling), name="polling"),
        server_task,
        asyncio.create_task(stopped.wait(), name="shutdown-signal"),
    ]
    if settings.users and settings.notification_time:
        tasks.append(
            asyncio.create_task(
                run_after_server_start(server, run_receptionist_notifications), name="receptionist-notifications"
            )
        )
    try:
        # A normal poller/server stop must also stop the other services, not wait a week for the scheduler.
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
        if server_task in done and not server.started:
            raise RuntimeError("Notification server failed before Accounts startup completed")
    finally:
        server.should_exit = True
        for task in tasks:
            if task is not server_task:
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for sig, previous in previous_handlers.items():
            signal.signal(sig, previous)
        await dp.storage.close()
        await api_client.aclose()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
