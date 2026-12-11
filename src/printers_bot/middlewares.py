from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.dispatcher.flags import get_flag
from aiogram.types import CallbackQuery, Message, TelegramObject
from aiogram.utils.chat_action import ChatActionSender

from src.common_aiogram import callback_message


class ChatActionMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        chat_action = get_flag(data, "chat_action")
        if chat_action is None:
            return await handler(event, data)
        if isinstance(event, Message):
            chat_id = event.chat.id
        elif isinstance(event, CallbackQuery):
            chat_id = callback_message(event).chat.id
        else:
            return await handler(event, data)
        async with ChatActionSender(bot=data["bot"], chat_id=chat_id, action=chat_action):
            return await handler(event, data)
