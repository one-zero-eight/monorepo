import datetime as dtm
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage
from sqlalchemy import select

from src.common_datetime import moscow_now
from src.music_room.models import Booking, User
from src.music_room.modules.users.schemas import UserStatus
from src.music_room.storage import SQLAlchemyStorage


@pytest.mark.asyncio
async def test_poll_only_marks_delivered_inactive_users(music_room_process_database_url: str):
    from scripts.music_room.notifications import broadcast
    from src.music_room_bot import constants

    storage = SQLAlchemyStorage(music_room_process_database_url)
    now = moscow_now().replace(tzinfo=None)
    try:
        async with storage.sessionmaker.begin() as session:
            for uid in range(1, 7):
                user = User(
                    id=uid, name="Alice" if uid in (2, 4, 6) else "Анна", email=f"{uid}@example.org", telegram_id=uid
                )
                if uid == 3:
                    user.status = UserStatus.BANNED
                if uid in (2, 4, 5, 6):
                    start = now + dtm.timedelta(days={2: 1, 4: -10, 5: 1, 6: -365}[uid])
                    user.booking.append(Booking(time_start=start, time_end=start + dtm.timedelta(hours=1)))
                session.add(user)

        async def inactive() -> list[int]:
            async with storage.sessionmaker() as session:
                return list(await session.scalars(select(User.id).where(~User.is_using_music_room).order_by(User.id)))

        assert await broadcast(storage, None, months=None, delay=0) == 0
        assert await inactive() == []
        bot = AsyncMock(spec=Bot)
        assert await broadcast(storage, bot, months=6, delay=0) == 0
        assert [call.args[0] for call in bot.send_message.await_args_list] == [2, 4]
        assert await inactive() == []

        bot.reset_mock()
        blocked = TelegramForbiddenError(method=SendMessage(chat_id=4, text="test"), message="blocked")
        bot.send_message.side_effect = [None, None, blocked, None]
        assert await broadcast(storage, bot, months=None, delay=0) == 1
        calls = bot.send_message.await_args_list
        assert [call.args[0] for call in calls] == [1, 2, 4, 6]
        assert calls[0].args[1] == constants.still_using_poll_message
        assert calls[0].kwargs["reply_markup"].inline_keyboard[0][0].callback_data == "still_using_poll:yes"
        assert calls[1].args[1] == constants.russian_name_reminder_message
        assert await inactive() == [1, 6]
    finally:
        await storage.close_connection()
