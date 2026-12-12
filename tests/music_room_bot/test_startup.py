"""The supervisor must not start outbound bot jobs before the HTTP-owned Accounts client is ready."""

import asyncio

import pytest
import uvicorn
from fastapi import FastAPI

from src.music_room_bot.__main__ import run_after_server_start


@pytest.mark.asyncio
async def test_polling_and_notifications_wait_for_server_startup():
    server = uvicorn.Server(uvicorn.Config(FastAPI()))
    started = []

    async def job():
        started.append(True)

    tasks = [asyncio.create_task(run_after_server_start(server, job)) for _ in range(2)]
    await asyncio.sleep(0.02)
    assert started == []
    server.started = True
    await asyncio.wait_for(asyncio.gather(*tasks), timeout=1)
    assert started == [True, True]


@pytest.mark.asyncio
async def test_failed_or_cancelled_startup_does_not_run_outbound_job():
    server = uvicorn.Server(uvicorn.Config(FastAPI()))
    started = []

    async def job():
        started.append(True)

    task = asyncio.create_task(run_after_server_start(server, job))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert started == []
