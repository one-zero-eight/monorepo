__all__ = ["app"]

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import partial

from fastapi import FastAPI
from sqlalchemy import select
from starlette.middleware.cors import CORSMiddleware

from src.accounts_runtime import accounts_lifespan
from src.auth.service_to_service import optional_service_client
from src.clients.music_room_bot import MusicRoomBotClient
from src.common_fastapi import (
    MIT_LICENSE_INFO,
    ONE_ZERO_EIGHT_CONTACT_INFO,
    generate_unique_operation_id,
    popule_openapi_tags,
    tune_fastapi,
)
from src.logging_ import logger
from src.music_room.config import root_settings, settings
from src.music_room.notifications import run_booking_notifications
from src.music_room.storage import SQLAlchemyStorage


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    async with (
        accounts_lifespan(
            app,
            service_name="music-room",
            environment=root_settings.environment,
            api_url=settings.accounts.api_url,
            api_key=settings.accounts.api_key,
            local_signing_key=root_settings.local_signing_key,
            logger=logger,
        ) as accounts,
        optional_service_client(
            accounts, settings.music_room_bot_integration, "music-room-bot", partial(MusicRoomBotClient, timeout=5)
        ) as bot_client,
    ):
        storage = SQLAlchemyStorage(settings.db_url.get_secret_value())
        notifications: asyncio.Task[None] | None = None
        try:
            async with storage.engine.connect() as connection:
                await connection.execute(select(1))
            app.state.sql_storage = storage
            if bot_client is not None:
                notifications = asyncio.create_task(
                    run_booking_notifications(storage, bot_client), name="booking-notifications"
                )
            yield
        finally:
            if notifications is not None:
                notifications.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await notifications
            await storage.close_connection()


app = FastAPI(
    title="InNoHassle Music room API",
    summary="Music room booking service for InNoHassle ecosystem.",
    description="""
### About this project

This is the API for Music room project in InNoHassle ecosystem developed by one-zero-eight community.

Using this API you can book music room at Innopolis Sport center.

Backend is developed using FastAPI framework on Python.

Note: API is unstable. Endpoints and models may change in the future.

Useful links:
- [Music room API and Bot source code](https://github.com/one-zero-eight/monorepo)
- [InNoHassle Website](https://innohassle.ru/)
""",
    version="0.1.0",
    contact=ONE_ZERO_EIGHT_CONTACT_INFO,
    license_info=MIT_LICENSE_INFO,
    openapi_tags=[],
    servers=[
        {"url": settings.app_root_path, "description": "Current"},
        {
            "url": "https://api.innohassle.ru/music-room/v0",
            "description": "Production environment",
        },
        {
            "url": "https://api.innohassle.ru/music-room/staging-v0",
            "description": "Staging environment",
        },
    ],
    root_path=settings.app_root_path,
    root_path_in_servers=False,
    generate_unique_id_function=generate_unique_operation_id,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    swagger_ui_oauth2_redirect_url=None,
)
tune_fastapi(app, root_settings, logger=logger, metrics_namespace="music_room")

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=settings.cors_allow_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

import src.music_room.modules.auth.routes  # noqa: E402
import src.music_room.modules.bookings.routes  # noqa: E402
import src.music_room.modules.users.routes  # noqa: E402
import src.music_room.routes  # noqa: E402

app.include_router(src.music_room.modules.auth.routes.router)
popule_openapi_tags(app, src.music_room.modules.auth.routes)
app.include_router(src.music_room.routes.router)
popule_openapi_tags(app, src.music_room.routes)
app.include_router(src.music_room.modules.bookings.routes.router)
popule_openapi_tags(app, src.music_room.modules.bookings.routes)
app.include_router(src.music_room.modules.users.routes.router)
popule_openapi_tags(app, src.music_room.modules.users.routes)
