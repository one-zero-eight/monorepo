from typing import Any

from aiogram.filters import Filter
from aiogram.types import TelegramObject, User

from src.music_room_bot.api_client import MusicRoomApi


class RegisteredUserFilter(Filter):
    async def __call__(
        self, event: TelegramObject, event_from_user: User, api_client: MusicRoomApi
    ) -> bool | dict[str, Any]:
        telegram_id = event_from_user.id
        username = event_from_user.username

        if username:
            api_user_id = await api_client.sync_telegram_alias(telegram_id, username)
        else:
            me = await api_client.get_me(telegram_id)
            api_user_id = me.id if me else None

        if api_user_id is None:
            return False
        return {"api_user_id": api_user_id}


class EmptyUsernameFilter(Filter):
    async def __call__(self, event: TelegramObject, event_from_user: User) -> bool:
        return bool(event_from_user.username)
