__all__ = ["app"]

from collections.abc import AsyncGenerator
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
from src.printers.config import root_settings, settings
from src.printers.modules.printing.repository import printing_repository
from src.printers.modules.scanning.repository import scanning_repository
from src.printers.modules.scanning.tools.auto_crop import auto_crop_model
from src.printers.mongo import document_models
from src.printers.temp_files import temp_directory


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    async with accounts_lifespan(
        app,
        service_name="printers",
        environment=root_settings.environment,
        api_url=settings.accounts.api_url,
        api_key=settings.accounts.api_key,
        local_signing_key=root_settings.local_signing_key,
        logger=logger,
    ):
        beanie_store = await setup_beanie(settings.mongo.uri, "printers", document_models)
        app.state.beanie_store = beanie_store
        try:
            auto_crop_model.load(settings.auto_crop_model_path)
            printing_repository.connect(
                settings.cups_server,
                settings.cups_port,
                settings.cups_user,
                settings.cups_password.get_secret_value() if settings.cups_password else None,
            )
            temp_directory.setup(settings.temp_dir)
            yield
        finally:
            await printing_repository.close()
            await scanning_repository.close()
            temp_directory.cleanup()
            await beanie_store.close()


app = FastAPI(
    title="Printers",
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
tune_fastapi(app, root_settings, logger=logger, metrics_namespace="printers")

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=settings.cors_allow_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

import src.printers.modules.printing.routes  # noqa: E402
import src.printers.modules.scanning.routes  # noqa: E402
import src.printers.modules.users.routes  # noqa: E402

app.include_router(src.printers.modules.printing.routes.router)
popule_openapi_tags(app, src.printers.modules.printing.routes)
app.include_router(src.printers.modules.scanning.routes.router)
popule_openapi_tags(app, src.printers.modules.scanning.routes)
app.include_router(src.printers.modules.users.routes.router)
popule_openapi_tags(app, src.printers.modules.users.routes)
