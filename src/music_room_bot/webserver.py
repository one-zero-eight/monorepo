"""Notification webserver called by the Music Room API."""

__all__ = ["app"]

import datetime as dtm

from aiogram import Bot
from fastapi import APIRouter, FastAPI, Request
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from pydantic import BaseModel

from src.common_datetime import MOSCOW_TZ, moscow_now
from src.common_fastapi import (
    MIT_LICENSE_INFO,
    ONE_ZERO_EIGHT_CONTACT_INFO,
    generate_unique_operation_id,
    tune_fastapi,
)
from src.logging_ import logger
from src.music_room_bot.dependencies import BotTokenDep

router = APIRouter(tags=["Notifications"], route_class=AutoDeriveResponsesAPIRoute)


class BookingInfo(BaseModel):
    telegram_id: int
    booking_id: int
    time_start: dtm.datetime
    time_end: dtm.datetime


@router.post("/booking/notify")
async def notify_user_about_booking(booking: BookingInfo, _: BotTokenDep, request: Request) -> None:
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


app = FastAPI(
    title="InNoHassle Music Room Bot",
    summary="Notification webserver of the Music Room Telegram bot",
    version="0.1.0",
    contact=ONE_ZERO_EIGHT_CONTACT_INFO,
    license_info=MIT_LICENSE_INFO,
    openapi_tags=[],
    generate_unique_id_function=generate_unique_operation_id,
    docs_url=None,
    redoc_url=None,
    swagger_ui_oauth2_redirect_url=None,
)
tune_fastapi(app, logger=logger, metrics_namespace="music_room_bot")
app.include_router(router)
