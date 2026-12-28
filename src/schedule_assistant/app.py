__all__ = ["app"]

from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.requests import Request
from fastapi.responses import PlainTextResponse
from fastapi_swagger import patch_fastapi
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware

from src.accounts_runtime import accounts_lifespan
from src.auth.service_to_service import service_http
from src.clients.room_booking import RoomBookingClient
from src.common_fastapi import generate_unique_operation_id, popule_openapi_tags, tune_fastapi
from src.logging_ import logger
from src.schedule_assistant import docs
from src.schedule_assistant.config import root_settings, settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    from src.schedule_assistant.modules.bookings.client import HTTP_TIMEOUT_SECONDS, BookingClient
    from src.schedule_assistant.modules.bookings.jobs import resume_jobs, stop_background_jobs
    from src.schedule_assistant.storage import clear_engine_cache, get_engine, get_session_factory

    async with (
        accounts_lifespan(
            app,
            service_name="schedule-assistant",
            environment=root_settings.environment,
            api_url=settings.accounts.api_url,
            api_key=settings.accounts.api_key,
            local_signing_key=root_settings.local_signing_key,
            logger=logger,
        ) as accounts,
        AsyncExitStack() as stack,
    ):
        engine = get_engine()
        stack.callback(clear_engine_cache)
        stack.callback(engine.dispose)
        app.state.engine = engine
        app.state.sessionmaker = get_session_factory()
        integration = settings.room_booking_integration
        api = None
        if integration.enabled:
            http = await stack.enter_async_context(service_http(accounts, integration, audience="room-booking"))
            api = RoomBookingClient(http, str(http.base_url), timeout=HTTP_TIMEOUT_SECONDS)
        app.state.booking_client = BookingClient(api)
        if api is not None:
            stack.push_async_callback(stop_background_jobs)
            resume_jobs(app.state.booking_client)
        yield


app = FastAPI(
    title=docs.TITLE,
    summary=docs.SUMMARY,
    description=docs.DESCRIPTION,
    version=docs.VERSION,
    contact=docs.CONTACT_INFO,
    license_info=docs.LICENSE_INFO,
    openapi_tags=docs.TAGS_INFO,
    servers=[
        {"url": settings.app_root_path, "description": "Current"},
        {
            "url": "https://api.innohassle.ru/schedule-assistant/v0",
            "description": "Production environment",
        },
        {
            "url": "https://api.innohassle.ru/schedule-assistant/staging-v0",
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
tune_fastapi(app, root_settings, logger=logger, metrics_namespace="schedule_assistant")
patch_fastapi(app)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    as_validation_error = ValidationError.from_exception_data(
        str(request.url.path),
        line_errors=exc.errors(),  # type: ignore
    )
    error_str = str(as_validation_error)
    logger.warning(error_str, exc_info=False)
    return PlainTextResponse(error_str, status_code=422)


@app.exception_handler(Exception)
async def parser_exception_handler(request: Request, exc: Exception):
    if isinstance(exc, StarletteHTTPException):
        return await custom_http_exception_handler(request, exc)
    if "/parser/" not in request.url.path:
        logger.exception("Unhandled exception")
    return PlainTextResponse("Internal Server Error", status_code=500)


@app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException):
    logger.warning(exc, exc_info=exc)
    return await http_exception_handler(request, exc)


app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=settings.cors_allow_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from src.schedule_assistant.modules.bookings import routes as bookings_routes  # noqa: E402
from src.schedule_assistant.modules.distributions import routes as distributions_routes  # noqa: E402
from src.schedule_assistant.modules.instructor_preferences import routes as instructor_preferences_routes  # noqa: E402
from src.schedule_assistant.modules.issues import routes as issues_routes  # noqa: E402
from src.schedule_assistant.modules.parser import routes as parser_routes  # noqa: E402
from src.schedule_assistant.modules.public_timetable import routes as public_timetable_routes  # noqa: E402
from src.schedule_assistant.modules.schedule import routes as schedule_routes  # noqa: E402
from src.schedule_assistant.modules.schedule_config import routes as schedule_config_routes  # noqa: E402
from src.schedule_assistant.modules.terms import routes as terms_routes  # noqa: E402
from src.schedule_assistant.modules.users import routes as users_routes  # noqa: E402

app.include_router(bookings_routes.term_router)
app.include_router(bookings_routes.router)
popule_openapi_tags(app, bookings_routes)
app.include_router(distributions_routes.router)
popule_openapi_tags(app, distributions_routes)
app.include_router(instructor_preferences_routes.term_router)
app.include_router(instructor_preferences_routes.router)
popule_openapi_tags(app, instructor_preferences_routes)
app.include_router(issues_routes.router)
popule_openapi_tags(app, issues_routes)
app.include_router(parser_routes.router)
popule_openapi_tags(app, parser_routes)
app.include_router(public_timetable_routes.router)
popule_openapi_tags(app, public_timetable_routes)
app.include_router(schedule_routes.router)
app.include_router(schedule_routes.s2s_router)
popule_openapi_tags(app, schedule_routes)
app.include_router(schedule_config_routes.router)
popule_openapi_tags(app, schedule_config_routes)
app.include_router(terms_routes.router)
popule_openapi_tags(app, terms_routes)
app.include_router(users_routes.term_router)
app.include_router(users_routes.router)
popule_openapi_tags(app, users_routes)
