from aiogram import Bot, html
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from src.common_aiogram import callback_message
from src.printers_bot.api_client import PrintersApi
from src.printers_bot.fsm_context import PrinterFSMContext
from src.printers_bot.routers.printing.printing_tools import discard_job_settings_message
from src.printers_bot.routers.scanning.scanning_tools import (
    format_configure_message,
    format_scanning_message,
    format_scanning_paused_message,
)
from src.printers_bot.routers.tools import edit_message_text_anyway


class ScanWork(StatesGroup):
    settings_menu = State()

    setup_mode = State()
    setup_quality = State()
    setup_scanner = State()
    setup_sides = State()
    setup_crop = State()
    setup_name = State()

    scanning = State()
    pause_menu = State()


async def gracefully_interrupt_scanning_state(
    callback_or_message: CallbackQuery | Message, state: PrinterFSMContext, bot: Bot, api_client: PrintersApi
):
    current_state = await state.get_state()
    data = await state.get_data()
    message = (
        callback_message(callback_or_message) if isinstance(callback_or_message, CallbackQuery) else callback_or_message
    )

    if current_state in (
        ScanWork.settings_menu,
        ScanWork.setup_mode,
        ScanWork.setup_quality,
        ScanWork.setup_scanner,
        ScanWork.setup_sides,
    ):
        await discard_job_settings_message(data, message, state, bot)
        assert "confirmation_message_id" in data
        scanner_status = await api_client.get_scanner_status(state.key.user_id, data["scanner"])
        text, _ = format_configure_message(data, scanner_status)
        await edit_message_text_anyway(
            data["confirmation_message_id"],
            f"{text}\n{html.italic('This job has expired 🕒')}",
            None,
            message.chat.id,
            bot,
        )
    elif current_state == ScanWork.scanning:
        assert "confirmation_message_id" in data
        scanner_status = await api_client.get_scanner_status(state.key.user_id, data.get("scanner"))
        text = format_scanning_message(data, scanner_status, "cancelled")
        await edit_message_text_anyway(data["confirmation_message_id"], text, None, message.chat.id, bot)
    elif current_state == ScanWork.pause_menu:
        assert "confirmation_message_id" in data
        scanner_status = await api_client.get_scanner_status(state.key.user_id, data.get("scanner"))
        assert scanner_status is not None
        if scanner_status.scanner and "scan_job_id" in data:
            await api_client.cancel_manual_scan(state.key.user_id, scanner_status.scanner, data["scan_job_id"])
        caption, markup = format_scanning_paused_message(data, scanner_status, is_finished=True)
        try:
            await bot.edit_message_caption(
                caption=caption,
                chat_id=message.chat.id,
                message_id=data["confirmation_message_id"],
                reply_markup=markup,
            )
        except TelegramBadRequest:
            pass
