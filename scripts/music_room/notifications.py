"""One-off Music Room notifications using the same Moscow wall time as stored bookings."""

import asyncio
import datetime as dtm
from functools import partial

from aiogram import Bot
from sqlalchemy import select, update

from scripts.telegram_delivery import create_bot, deliver
from src.common_datetime import moscow_now
from src.music_room.config import settings
from src.music_room.models import Booking, User
from src.music_room.modules.users.schemas import UserStatus
from src.music_room.storage import SQLAlchemyStorage
from src.music_room_bot import constants
from src.music_room_bot.config import settings as bot_settings
from src.music_room_bot.routers.poll import build_still_using_keyboard
from src.music_room_bot.validators import is_english_name


async def send_poll(storage: SQLAlchemyStorage, bot: Bot, user_id: int, telegram_id: int) -> None:
    # Lock only this user until Telegram accepts the poll. A failed send rolls back;
    # a quick reply or a concurrent booking can then set the flag back to true.
    async with storage.sessionmaker.begin() as session:
        target = await session.scalar(
            update(User)
            .where(
                User.id == user_id,
                User.telegram_id == telegram_id,
                User.status != UserStatus.BANNED,
                ~User.booking.any(Booking.time_end >= moscow_now().replace(tzinfo=None)),
            )
            .values(is_using_music_room=False)
            .returning(User.id)
        )
        if target is not None:
            await bot.send_message(
                telegram_id, constants.still_using_poll_message, reply_markup=build_still_using_keyboard()
            )


async def broadcast(storage: SQLAlchemyStorage, bot: Bot | None, *, months: float | None, delay: float) -> int:
    now = moscow_now().replace(tzinfo=None)
    query = (
        select(User.id, User.telegram_id, User.name, User.booking.any(Booking.time_end >= now))
        .where(User.telegram_id.is_not(None))
        .order_by(User.id)
    )
    if months is None:
        query = query.where(User.status != UserStatus.BANNED)
    else:
        cutoff = now - dtm.timedelta(days=months * 30.4375)
        query = query.where(User.booking.any(Booking.time_start >= cutoff))
    async with storage.sessionmaker() as session:
        users = (await session.execute(query)).all()

    failed = 0
    for user_id, telegram_id, name, active in users:
        poll = months is None and not active
        if not poll and not is_english_name(name):
            continue
        if bot is None:
            print(f"Would send {'poll and mark inactive' if poll else 'name reminder'}: user_id={user_id}")
            continue
        if poll:
            sent = await deliver(partial(send_poll, storage, bot, user_id, telegram_id), user_id)
        else:
            sent = await deliver(
                partial(bot.send_message, telegram_id, constants.russian_name_reminder_message), user_id
            )
        failed += int(not sent)
        await asyncio.sleep(delay)
    return failed


async def run(*, execute: bool, delay: float, months: float | None = None) -> None:
    storage = SQLAlchemyStorage(settings.db_url.get_secret_value())
    try:
        if not execute:
            await broadcast(storage, None, months=months, delay=delay)
            return
        if settings.bot_token != bot_settings.bot_token:
            raise SystemExit("Music Room API and bot tokens differ")
        async with create_bot(bot_settings.bot_token, bot_settings.proxy_url) as bot:
            failed = await broadcast(storage, bot, months=months, delay=delay)
        if failed:
            raise SystemExit(f"Failed deliveries: {failed}")
    finally:
        await storage.close_connection()
