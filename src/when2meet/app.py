__all__ = ["app"]

from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from src.accounts_runtime import accounts_lifespan
from src.auth.service_to_service import service_http
from src.clients.room_booking import ApiError
from src.common_beanie import setup_beanie
from src.common_fastapi import (
    MIT_LICENSE_INFO,
    ONE_ZERO_EIGHT_CONTACT_INFO,
    generate_unique_operation_id,
    popule_openapi_tags,
    tune_fastapi,
)
from src.logging_ import logger

from .config import root_settings, settings
from .room_booking import RoomBookings, room_booking_error


@asynccontextmanager
async def lifespan(app: FastAPI):
    from src.when2meet.mongo import document_models

    async with (
        accounts_lifespan(
            app,
            service_name="when2meet",
            environment=root_settings.environment,
            api_url=settings.accounts.api_url,
            api_key=settings.accounts.api_key,
            local_signing_key=root_settings.local_signing_key,
            logger=logger,
        ) as accounts,
        AsyncExitStack() as stack,
    ):
        integration = settings.room_booking_integration
        http = None
        if integration.enabled:
            http = await stack.enter_async_context(service_http(accounts, integration, audience="room-booking"))

        app.state.room_bookings = RoomBookings(http)
        beanie_store = await setup_beanie(settings.mongo.uri, settings.service_name, document_models)
        stack.push_async_callback(beanie_store.close)
        app.state.beanie_store = beanie_store
        yield


app = FastAPI(
    title="InNoHassle When2Meet API",
    summary="InNoHassle service API.",
    description="### About this project\n\nService foundation for When2Meet designed during SWP course.",
    version="0.2.0",
    contact=ONE_ZERO_EIGHT_CONTACT_INFO,
    license_info=MIT_LICENSE_INFO,
    openapi_tags=[
        {
            "name": "Meetings",
            "description": "Operations for creating and managing meetings, including tracking participant availability and scheduling time slots.",
        }
    ],
    servers=[{"url": settings.app_root_path, "description": "MVP v0"}],
    root_path=settings.app_root_path,
    root_path_in_servers=False,
    generate_unique_id_function=generate_unique_operation_id,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    swagger_ui_oauth2_redirect_url=None,
    swagger_ui_parameters={"filter": True},
)
tune_fastapi(app, root_settings, logger=logger, metrics_namespace="when2meet")

app.exception_handler(ApiError)(room_booking_error)

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=settings.cors_allow_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

import src.when2meet.modules.events.routes  # noqa: E402

app.include_router(src.when2meet.modules.events.routes.router)
popule_openapi_tags(app, src.when2meet.modules.events.routes)
