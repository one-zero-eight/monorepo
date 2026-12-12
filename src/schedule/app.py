__all__ = ["app"]

import json
from contextlib import asynccontextmanager
from functools import partial

import httpx
from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from src.accounts_runtime import accounts_lifespan
from src.auth.service_to_service import service_client
from src.clients import events, music_room, room_booking, schedule_assistant, sport_v3
from src.common_config import Environment
from src.common_fastapi import generate_unique_operation_id, popule_openapi_tags, register_client_errors, tune_fastapi
from src.logging_ import logger
from src.schedule import docs
from src.schedule.config import environment, root_settings, settings
from src.schedule.modules.predefined.storage import JsonPredefinedUsers
from src.schedule.modules.predefined.utils import setup_predefined_data_from_object
from src.schedule.modules.schedule_assistant.client import ScheduleAssistantClient
from src.schedule.storage import SQLAlchemyStorage


def setup_predefined_data_from_file() -> None:
    from src.schedule.modules.predefined.repository import predefined_repository

    predefined_path = settings.predefined_dir / "innopolis_user_data.json"
    if not predefined_path.exists():
        predefined_json = {"users": [], "academic_groups": []}
    else:
        with predefined_path.open(encoding="utf-8") as predefined_file:
            predefined_json = json.load(predefined_file)

    predefined_storage = JsonPredefinedUsers.from_jsons(predefined_json)
    setup_predefined_data_from_object(predefined_storage)
    _ = predefined_repository


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with (
        accounts_lifespan(app, "schedule", settings.accounts, root_settings) as accounts,
        service_client(
            accounts, settings.events_integration, "events", partial(events.EventsClient, timeout=60)
        ) as events_api,
        service_client(
            accounts, settings.music_room_integration, "music-room", partial(music_room.MusicRoomClient, timeout=60)
        ) as music_api,
        service_client(
            accounts,
            settings.room_booking_integration,
            "room-booking",
            partial(room_booking.RoomBookingClient, timeout=60),
        ) as rooms_api,
        service_client(
            accounts,
            settings.schedule_assistant_integration,
            "schedule-assistant",
            partial(schedule_assistant.ScheduleAssistantClient, timeout=60),
        ) as assistant_api,
        httpx.AsyncClient(base_url=settings.sport_integration.api_url) as sport_http,
    ):
        app.state.events = events_api if settings.events_integration.enabled else None
        app.state.music_room = music_api if settings.music_room_integration.enabled else None
        app.state.room_booking = rooms_api if settings.room_booking_integration.enabled else None
        app.state.schedule_assistant = ScheduleAssistantClient(
            assistant_api, enabled=settings.schedule_assistant_integration.enabled
        )
        app.state.sport_http = sport_http
        storage = SQLAlchemyStorage.from_url(settings.db_url.get_secret_value())
        app.state.sql_storage = storage
        try:
            setup_predefined_data_from_file()
            yield
        finally:
            await storage.close_connection()


app = FastAPI(
    title=docs.TITLE,
    summary=docs.SUMMARY,
    description=docs.DESCRIPTION,
    version="0.1.0",
    contact=docs.CONTACT_INFO,
    license_info=docs.LICENSE_INFO,
    openapi_tags=docs.TAGS_INFO,
    servers=[
        {"url": settings.app_root_path, "description": "Current"},
        {
            "url": "https://api.innohassle.ru/schedule/v0",
            "description": "Production environment",
        },
        {
            "url": "https://api.innohassle.ru/schedule/staging-v0",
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
tune_fastapi(app, root_settings, logger=logger, metrics_namespace="schedule")
register_client_errors(app, schedule_assistant.ClientError, "Schedule Assistant")
register_client_errors(app, events.ClientError, "Events")
register_client_errors(app, music_room.ClientError, "Music Room")
register_client_errors(app, room_booking.ClientError, "Room Booking")
register_client_errors(app, sport_v3.ClientError, "Sport")

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=settings.cors_allow_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

import src.schedule.modules.event_groups.routes  # noqa: E402
import src.schedule.modules.ics.routes  # noqa: E402
import src.schedule.modules.predefined.routes  # noqa: E402
import src.schedule.modules.tags.routes  # noqa: E402
import src.schedule.modules.users.routes  # noqa: E402

app.include_router(src.schedule.modules.event_groups.routes.router)
popule_openapi_tags(app, src.schedule.modules.event_groups.routes)
app.include_router(src.schedule.modules.ics.routes.router)
popule_openapi_tags(app, src.schedule.modules.ics.routes)
app.include_router(src.schedule.modules.predefined.routes.router)
popule_openapi_tags(app, src.schedule.modules.predefined.routes)
app.include_router(src.schedule.modules.tags.routes.router)
popule_openapi_tags(app, src.schedule.modules.tags.routes)
app.include_router(src.schedule.modules.users.routes.router)
popule_openapi_tags(app, src.schedule.modules.users.routes)

if environment == Environment.DEVELOPMENT:
    import logging

    logger.warning("Enable sqlalchemy logging")
    logging.basicConfig()
    logging.getLogger("sqlalchemy.engine").setLevel(logging.INFO)
