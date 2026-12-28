__all__ = ["app"]

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.cors import CORSMiddleware

from src.accounts_runtime import accounts_lifespan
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
async def lifespan(_app: FastAPI):
    async with accounts_lifespan(
        app,
        service_name="maps",
        environment=root_settings.environment,
        api_url=settings.accounts.api_url,
        api_key=settings.accounts.api_key,
        local_signing_key=root_settings.local_signing_key,
        logger=logger,
    ):
        yield


app = FastAPI(
    title="InNoHassle Maps API",
    summary="View maps of Innopolis University in InNoHassle.",
    description="""
### About this project

This is the API for Maps project in InNoHassle ecosystem developed by one-zero-eight community.

Using this API you can get maps images of Innopolis University and some metadata.

Backend is developed using FastAPI framework on Python.

Note: API is unstable. Endpoints and models may change in the future.

Useful links:
- [Maps API source code](https://github.com/one-zero-eight/maps)
- [InNoHassle Website](https://innohassle.ru/)
""",
    version="0.1.0",
    contact=ONE_ZERO_EIGHT_CONTACT_INFO,
    license_info=MIT_LICENSE_INFO,
    servers=[
        {"url": settings.app_root_path, "description": "Current"},
        {
            "url": "https://api.innohassle.ru/maps/v0",
            "description": "Production environment",
        },
        {
            "url": "https://api.innohassle.ru/maps/staging-v0",
            "description": "Staging environment",
        },
    ],
    openapi_tags=[],
    root_path=settings.app_root_path,
    root_path_in_servers=False,
    generate_unique_id_function=generate_unique_operation_id,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    swagger_ui_oauth2_redirect_url=None,
)
tune_fastapi(app, root_settings, logger=logger, metrics_namespace="maps")


app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=settings.cors_allow_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount(settings.static_mount_path, StaticFiles(directory=settings.static_directory), name="static")

import src.maps.routes  # noqa: E402

# Import routers above and include them below, also populate openapi_tags here if needed
app.include_router(src.maps.routes.router)
popule_openapi_tags(app, src.maps.routes)
# ^
