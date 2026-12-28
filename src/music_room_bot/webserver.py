"""Send upcoming booking reminders. A retry after a timeout may deliver a duplicate."""

__all__ = ["app"]

import datetime as dtm
import sys
from contextlib import asynccontextmanager

from aiogram import Bot
from fastapi import APIRouter, FastAPI, Request
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from pydantic import BaseModel

from src.accounts_runtime import accounts_lifespan
from src.auth.service_to_service import service_http
from src.common_datetime import MOSCOW_TZ, moscow_now
from src.common_fastapi import (
    MIT_LICENSE_INFO,
    ONE_ZERO_EIGHT_CONTACT_INFO,
    generate_unique_operation_id,
    popule_openapi_tags,
    tune_fastapi,
)
from src.logging_ import logger
from src.music_room_bot.config import root_settings, settings
from src.music_room_bot.dependencies import S2SDep

router = APIRouter(tags=["Notifications"], route_class=AutoDeriveResponsesAPIRoute)


class BookingInfo(BaseModel):
    telegram_id: int
    booking_id: int
    time_start: dtm.datetime
    time_end: dtm.datetime


@router.post("/s2s/booking/notify")
async def notify_user_about_booking(booking: BookingInfo, _: S2SDep, request: Request) -> None:
    """Remind the user about the booking starting soon; outdated notifications are skipped."""
    bot: Bot = request.app.state.bot
    time_till_booking = booking.time_start.replace(tzinfo=MOSCOW_TZ) - moscow_now()
    if time_till_booking > dtm.timedelta(seconds=0):
        seconds_till_booking = time_till_booking.seconds
        await bot.send_message(
            booking.telegram_id,
            f"Don't forget about your booking! It will start in {seconds_till_booking // 60} minutes. "
            "If you can't attend, please cancel the booking.\n"
            f"Your booking time: {booking.time_start.strftime('%H:%M')} - {booking.time_end.strftime('%H:%M')}.",
        )
        logger.info(f"Notification booking(id={booking.booking_id}), user(id={booking.telegram_id}) sent")
    else:
        logger.info(f"Notification booking(id={booking.booking_id}), user(id={booking.telegram_id}) is outdated")


@asynccontextmanager
async def lifespan(app: FastAPI):
    from src.music_room_bot.api_client import MusicRoomApi

    async with (
        accounts_lifespan(
            app,
            service_name="music-room-bot",
            environment=root_settings.environment,
            api_url=settings.accounts.api_url,
            api_key=settings.accounts.api_key,
            local_signing_key=root_settings.local_signing_key,
            logger=logger,
        ) as accounts,
        service_http(accounts, settings.music_room_integration, audience="music-room") as http,
    ):
        app.state.api_client = MusicRoomApi(http, str(http.base_url))
        yield


app = FastAPI(
    title="InNoHassle Music Room Bot",
    summary="Notification webserver of the Music Room Telegram bot",
    version="0.1.0",
    contact=ONE_ZERO_EIGHT_CONTACT_INFO,
    license_info=MIT_LICENSE_INFO,
    openapi_tags=[],
    lifespan=lifespan,
    generate_unique_id_function=generate_unique_operation_id,
    docs_url=None,
    redoc_url=None,
    swagger_ui_oauth2_redirect_url=None,
)
tune_fastapi(app, root_settings, logger=logger, metrics_namespace="music_room_bot")
app.include_router(router)
# This module owns the router; publish its shared authorization/delivery rules.
popule_openapi_tags(app, sys.modules[__name__])
