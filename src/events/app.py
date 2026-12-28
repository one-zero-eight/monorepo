__all__ = ["app"]

from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from src.accounts_runtime import accounts_lifespan
from src.auth.service_to_service import service_http
from src.clients.clubs import ClubsClient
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


@asynccontextmanager
async def lifespan(app: FastAPI):
    from src.common_minio import setup_minio
    from src.events.images_repo import images_repo
    from src.events.mongo import document_models

    async with (
        accounts_lifespan(
            app,
            service_name="events",
            environment=root_settings.environment,
            api_url=settings.accounts.api_url,
            api_key=settings.accounts.api_key,
            local_signing_key=root_settings.local_signing_key,
            logger=logger,
        ) as accounts,
        service_http(accounts, settings.clubs_integration, audience="clubs") as http,
    ):
        beanie_store = await setup_beanie(settings.mongo.uri, "events", document_models)
        try:
            app.state.beanie_store = beanie_store
            app.state.minio_store = setup_minio(settings.minio)
            images_repo.post_init(app.state.minio_store)
            app.state.clubs = ClubsClient(http, str(http.base_url))
            yield
        finally:
            await beanie_store.close()


app = FastAPI(
    title="Events",
    summary="Create, manage, and enroll in events.",
    description="""
### About this project

This is the API for the Events project developed by one-zero-eight community.

Club leaders and event managers create event drafts, moderators review and
publish them, and any authenticated user can view published events and enroll.
""",
    version="0.1.0",
    contact=ONE_ZERO_EIGHT_CONTACT_INFO,
    license_info=MIT_LICENSE_INFO,
    openapi_tags=[],
    servers=[
        {"url": settings.app_root_path, "description": "Current"},
    ],
    root_path=settings.app_root_path,
    root_path_in_servers=False,
    generate_unique_id_function=generate_unique_operation_id,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    swagger_ui_oauth2_redirect_url=None,
)
tune_fastapi(app, root_settings, logger=logger, metrics_namespace="events")

# CORS settings
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=settings.cors_allow_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

import src.events.modules.drafts.routes  # noqa: E402
import src.events.modules.events.routes  # noqa: E402
import src.events.modules.locales.routes  # noqa: E402
import src.events.modules.s2s.routes  # noqa: E402
import src.events.modules.submissions.routes  # noqa: E402
import src.events.modules.users.routes  # noqa: E402

app.include_router(src.events.modules.drafts.routes.router)
popule_openapi_tags(app, src.events.modules.drafts.routes)
app.include_router(src.events.modules.submissions.routes.router)
popule_openapi_tags(app, src.events.modules.submissions.routes)
app.include_router(src.events.modules.events.routes.router)
app.include_router(src.events.modules.events.routes.ics_router)
popule_openapi_tags(app, src.events.modules.events.routes)
app.include_router(src.events.modules.users.routes.router)
popule_openapi_tags(app, src.events.modules.users.routes)
app.include_router(src.events.modules.locales.routes.router)
popule_openapi_tags(app, src.events.modules.locales.routes)
app.include_router(src.events.modules.s2s.routes.router)
popule_openapi_tags(app, src.events.modules.s2s.routes)
