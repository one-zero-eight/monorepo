__all__ = ["app"]

from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from src.accounts_runtime import accounts_lifespan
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
    from src.forms.mongo import document_models

    async with accounts_lifespan(
        app,
        service_name="forms",
        environment=root_settings.environment,
        api_url=settings.accounts.api_url,
        api_key=settings.accounts.api_key,
        local_signing_key=root_settings.local_signing_key,
        logger=logger,
    ):
        beanie_store = await setup_beanie(settings.mongo.uri, "forms", document_models)
        app.state.beanie_store = beanie_store

        try:
            yield
        finally:
            await beanie_store.close()


app = FastAPI(
    title="Forms",
    summary="Forms API",
    description="""
### About this project

This is the API for Forms project developed by one-zero-eight community.
""",
    version="0.1.0",
    contact=ONE_ZERO_EIGHT_CONTACT_INFO,
    license_info=MIT_LICENSE_INFO,
    openapi_tags=[],
    servers=[{"url": settings.app_root_path, "description": "Current"}],
    root_path=settings.app_root_path,
    root_path_in_servers=False,
    generate_unique_id_function=generate_unique_operation_id,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    swagger_ui_oauth2_redirect_url=None,
)
tune_fastapi(app, root_settings, logger=logger, metrics_namespace="forms")


# CORS settings
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=settings.cors_allow_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

import src.forms.modules.links.routes  # noqa: E402

# Import routers above and include them below [do not edit this comment]
app.include_router(src.forms.modules.links.routes.router)
popule_openapi_tags(app, src.forms.modules.links.routes)
# ^
