__all__ = [
    "MIT_LICENSE_INFO",
    "ONE_ZERO_EIGHT_CONTACT_INFO",
    "configure_metrics",
    "generate_unique_operation_id",
    "popule_openapi_tags",
    "require_integration",
    "tune_fastapi",
]


import re
import secrets
from inspect import cleandoc
from logging import Logger
from types import ModuleType
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, status
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.requests import Request
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from fastapi_swagger import patch_fastapi
from prometheus_fastapi_instrumentator import Instrumentator
from pydantic import SecretStr
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.auth.openapi import configure_service_openapi
from src.clients import (
    clubs,
    events,
    maps,
    music_room,
    music_room_bot,
    printers,
    room_booking,
    schedule,
    schedule_assistant,
    sport_v3,
    when2meet,
)
from src.logging_ import logger

if TYPE_CHECKING:
    from src.config_root_schema import Settings

metrics_bearer_scheme = HTTPBearer(auto_error=False)


def configure_metrics(app: FastAPI, namespace: str, api_key: SecretStr) -> None:
    expected_api_key = api_key.get_secret_value()

    async def authorize_metrics(
        bearer: Annotated[HTTPAuthorizationCredentials | None, Depends(metrics_bearer_scheme)],
    ) -> None:
        if bearer is None or not secrets.compare_digest(bearer.credentials, expected_api_key):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid metrics credentials",
                headers={"WWW-Authenticate": "Bearer"},
            )

    Instrumentator(excluded_handlers=[r"^/metrics$"]).instrument(
        app,
        metric_namespace=namespace,
        metric_subsystem="api",
    ).expose(
        app,
        endpoint="/metrics",
        include_in_schema=False,
        dependencies=[Depends(authorize_metrics)],
    )


def tune_fastapi(
    app: FastAPI,
    root_settings: Settings,
    logger: Logger,
    metrics_namespace: str,
    use_auto_derive_route: bool = True,
    use_fastapi_swagger_patch: bool = True,
    use_custom_exception_handlers: bool = True,
) -> None:
    """
    Tune FastAPI with self-hosted Swagger distribution, custom exception handlers and auto derive responses.
    """

    app.state.logger = logger

    if use_auto_derive_route:
        app.router.route_class = AutoDeriveResponsesAPIRoute
    if use_fastapi_swagger_patch:
        patch_fastapi(app)
    if use_custom_exception_handlers:
        register_exception_handlers(app)

    # httpxgen emits an independent ClientError hierarchy for each service.
    for error_type, service in (
        (clubs.ClientError, "Clubs"),
        (events.ClientError, "Events"),
        (maps.ClientError, "Maps"),
        (music_room.ClientError, "Music Room"),
        (music_room_bot.ClientError, "Music Room Bot"),
        (printers.ClientError, "Printers"),
        (room_booking.ClientError, "Room Booking"),
        (schedule.ClientError, "Schedule"),
        (schedule_assistant.ClientError, "Schedule Assistant"),
        (sport_v3.ClientError, "Sport"),
        (when2meet.ClientError, "When2Meet"),
    ):
        _register_client_errors(app, error_type, service)

    configure_service_openapi(app, production=root_settings.environment == "production")
    metrics_settings = root_settings.metrics
    if metrics_settings is None:
        return

    configure_metrics(
        app,
        namespace=metrics_namespace,
        api_key=metrics_settings.api_key,
    )


def require_integration[T](client: T | None, name: str) -> T:
    if client is None:
        raise HTTPException(503, f"{name} integration is disabled")
    return client


def _register_client_errors(app: FastAPI, error_type: type[Exception], service: str) -> None:
    """Map unhandled upstream failures to 502 without exposing response bodies."""

    @app.exception_handler(error_type)
    async def upstream_error(request: Request, error: Exception):
        status_code = getattr(error, "status_code", None)
        detail = f"{service} request failed"
        if status_code is not None and not 200 <= status_code < 300:
            detail += f" with status {status_code}"
        request.app.state.logger.warning(detail)
        return await http_exception_handler(request, HTTPException(502, detail))


def register_exception_handlers(app: FastAPI) -> None:
    app.exception_handler(RequestValidationError)(validation_exception_handler)
    app.exception_handler(StarletteHTTPException)(custom_http_exception_handler)


async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """
    Log validation errors and return human-readable error message.
    Based on https://github.com/dantetemplar/fastapi-how-to-log#exceptions
    """
    # FastAPI strips exception objects from error contexts (e.g. EmailStr).
    # Reconstructing a Pydantic error can then fail instead of returning 422.
    request.app.state.logger.warning(str(exc), exc_info=False)
    return await request_validation_exception_handler(request, exc)


async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException):
    """
    Log raised HTTPException.
    Based on https://github.com/dantetemplar/fastapi-how-to-log#exceptions
    """
    request.app.state.logger.warning(exc, exc_info=exc)
    return await http_exception_handler(request, exc)


def safe_cleandoc(doc: str | None) -> str:
    return cleandoc(doc) if doc else ""


def doc_from_module(module: ModuleType) -> str:
    return safe_cleandoc(module.__doc__)


def generate_unique_operation_id(route: APIRoute) -> str:
    # Better names for operationId in OpenAPI schema.
    # It is needed because clients generate code based on these names.
    # Requires pair (tag name + function name) to be unique.
    # See fastapi.utils:generate_unique_id (default implementation).
    if route.tags:
        operation_id = f"{route.tags[0]}_{route.name}".lower()
    else:
        operation_id = route.name.lower()
    operation_id = re.sub(r"\W+", "_", operation_id)
    return operation_id


ONE_ZERO_EIGHT_CONTACT_INFO = {
    "name": "one-zero-eight (Telegram)",
    "url": "https://t.me/one_zero_eight",
}
MIT_LICENSE_INFO = {
    "name": "MIT License",
    "identifier": "MIT",
}


def popule_openapi_tags(app: FastAPI, router_module: ModuleType) -> None:
    """
    Append to openapi_tags {"name": tag_name, "description": module docstring}
    where tag_name is first tag of router and module docstring is module docstring.
    """
    openapi_tags = app.openapi_tags

    if openapi_tags is None:  # pragma: no cover
        raise ValueError("openapi_tags of app is None")

    if not hasattr(router_module, "router"):  # pragma: no cover
        raise ValueError("router_module has no router variable")

    router: APIRouter = router_module.router

    # check if router has any tags, and get first of them
    if router.tags:
        tag_name = router.tags[0]
    else:
        logger.warning(
            f"router {router_module.__name__} has no tags, so we will not add its documentation to openapi_tags"
        )
        return

    # check if tag name is already in openapi_tags
    if tag_name in openapi_tags:  # pragma: no cover
        raise ValueError(f"tag name {tag_name} is already in openapi_tags")

    # add tag to openapi_tags
    openapi_tags.append(
        {
            "name": tag_name,
            "description": doc_from_module(router_module),
        }
    )
