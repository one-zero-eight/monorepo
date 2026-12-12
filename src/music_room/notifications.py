"""
Booking reminders sent through the Music Room bot.

Exactly one API worker owns the reminders: the owner holds a PostgreSQL session-level advisory lock,
other workers retry acquiring it, so only one scheduler runs across workers or replicas.
"""

__all__ = ["run_booking_notifications"]

import asyncio
import datetime as dtm

import httpx
from sqlalchemy import func, select

from src.auth.service_to_service import ServiceToServiceAuth
from src.clients.music_room_bot import BookingInfo, ClientError, MusicRoomBotClient
from src.common_datetime import MOSCOW_TZ, moscow_now
from src.inh_accounts_sdk import InNoHassleAccounts
from src.logging_ import logger
from src.music_room.config import settings
from src.music_room.modules.bookings.repository import SqlBookingRepository
from src.music_room.modules.bookings.schemas import ViewBooking
from src.music_room.modules.users.repository import SqlUserRepository
from src.music_room.storage import SQLAlchemyStorage

NOTIFICATIONS_LOCK_ID = 0x6D75_7369_6372_6F6F  # "musicroo"
"PostgreSQL advisory lock key of the booking reminders owner"
CHECK_INTERVAL = dtm.timedelta(seconds=60)
"Bookings are checked every minute, a reminder is sent one hour before the start"
RETRY_DELAY_SECONDS = 5
CHECK_ATTEMPTS = 3


async def notify_user_about_booking(client: MusicRoomBotClient, telegram_id: int, booking: ViewBooking) -> None:
    """At-least-once delivery: retry after an error may duplicate an already sent message."""
    base_log_message = f"Notification webhook booking(id={booking.id}), user(id={telegram_id})"
    body = BookingInfo(
        telegram_id=telegram_id,
        booking_id=booking.id,
        time_start=booking.time_start,
        time_end=booking.time_end,
    )
    while True:
        logger.info(f"{base_log_message} sent")
        try:
            await client.notifications_notify_user_about_booking(body)
        except ClientError as error:
            logger.error(f"{base_log_message} failed: {error!r}")
        else:
            logger.info(f"{base_log_message} completed successfully")
            return
        await asyncio.sleep(RETRY_DELAY_SECONDS)


async def notify_users_about_upcoming_bookings(
    client: MusicRoomBotClient, now: dtm.datetime, storage: SQLAlchemyStorage
) -> None:
    async with storage.sessionmaker() as session:
        daily_bookings = await SqlBookingRepository(session).get_daily_bookings(now.date())
        users = await SqlUserRepository(session).get_multiple_users([booking.user_id for booking in daily_bookings])
    user_id_to_telegram_id = {user.id: user.telegram_id for user in users}
    for booking in daily_bookings:
        notification_time = booking.time_start.replace(tzinfo=MOSCOW_TZ) - dtm.timedelta(hours=1)
        if dtm.timedelta(seconds=0) <= notification_time - now < CHECK_INTERVAL:
            await notify_user_about_booking(client, user_id_to_telegram_id[booking.user_id], booking)


async def check_bookings(client: MusicRoomBotClient, storage: SQLAlchemyStorage) -> None:
    """Run one check, retrying it on failure."""
    for attempt in range(1, CHECK_ATTEMPTS + 1):
        try:
            await notify_users_about_upcoming_bookings(client, moscow_now(), storage)
            return
        except Exception:  # noqa: BLE001 # a failed check is retried, the loop keeps running
            logger.error(f"Booking notifications check failed (attempt {attempt}/{CHECK_ATTEMPTS})", exc_info=True)
            if attempt < CHECK_ATTEMPTS:
                await asyncio.sleep(RETRY_DELAY_SECONDS)


async def run_booking_notifications(storage: SQLAlchemyStorage, accounts: InNoHassleAccounts) -> None:
    """Send booking reminders while this process owns the advisory lock, otherwise wait for the owner to stop."""
    bot_settings = settings.music_room_bot
    async with httpx.AsyncClient(auth=ServiceToServiceAuth(accounts, bot_settings, audience="music-room-bot")) as http:
        client = MusicRoomBotClient(http, bot_settings.api_url, timeout=5)
        while True:
            try:
                async with storage.engine.connect() as connection:
                    await connection.execution_options(isolation_level="AUTOCOMMIT")
                    if await connection.scalar(select(func.pg_try_advisory_lock(NOTIFICATIONS_LOCK_ID))):
                        logger.info("This worker owns booking notifications")
                        try:
                            while True:
                                await check_bookings(client, storage)
                                await asyncio.sleep(CHECK_INTERVAL.total_seconds())
                                # Ensure the lock connection is still alive before the next check
                                await connection.scalar(select(1))
                        finally:
                            await asyncio.shield(
                                connection.scalar(select(func.pg_advisory_unlock(NOTIFICATIONS_LOCK_ID)))
                            )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 # e.g. a lost database connection, ownership is acquired again
                logger.error("Booking notifications loop failed", exc_info=True)
            await asyncio.sleep(CHECK_INTERVAL.total_seconds())
