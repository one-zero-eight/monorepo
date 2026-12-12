from typing import Any

from aiogram.filters import Filter
from aiogram.types import (
    CallbackQuery,
    TelegramObject,
)

from src.common_aiogram import callback_message
from src.printers_bot.api_client import PrintersUserApi
from src.printers_bot.fsm_context import PrinterFSMContext


class InnohassleUserFilter(Filter):
    async def __call__(self, event: TelegramObject, api: PrintersUserApi) -> bool | dict[str, Any]:
        innohassle_user_id = await api.get_innohassle_user_id()
        if innohassle_user_id is None:
            return False
        return {"innohassle_user_id": innohassle_user_id}


class CallbackFromConfirmationMessageFilter(Filter):
    async def __call__(self, callback: CallbackQuery, state: PrinterFSMContext) -> bool:
        return callback_message(callback).message_id == (await state.get_data()).get("confirmation_message_id", None)
