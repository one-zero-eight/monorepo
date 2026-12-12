from typing import Any

from aiogram.filters import Filter
from aiogram.types import TelegramObject, User

from src.music_room_bot.api_client import MusicRoomUserApi


class RegisteredUserFilter(Filter):
    async def __call__(self, event: TelegramObject, api: MusicRoomUserApi) -> bool | dict[str, Any]:
        me = await api.get_me()
        return {"api_user_id": me.id} if me else False


class EmptyUsernameFilter(Filter):
    async def __call__(self, event: TelegramObject, event_from_user: User) -> bool:
        return bool(event_from_user.username)
