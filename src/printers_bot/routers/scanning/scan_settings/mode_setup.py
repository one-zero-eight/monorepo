from typing import Literal

from aiogram import Bot, F, Router
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from src.common_aiogram import callback_message
from src.printers_bot.api_client import PrintersApi
from src.printers_bot.fsm_context import PrinterFSMContext
from src.printers_bot.routers.printing.printing_tools import discard_job_settings_message
from src.printers_bot.routers.scanning.scanning_states import ScanWork
from src.printers_bot.routers.scanning.scanning_tools import ScanConfigureCallback

router = Router(name="scan_mode_setup")


class ScanModeCallback(CallbackData, prefix="scan_mode"):
    mode: Literal["manual", "auto"]


async def start_scan_mode_setup(callback_or_message: CallbackQuery | Message, state: PrinterFSMContext, bot: Bot):
    await state.set_state(ScanWork.setup_mode)

    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Manual Scan", callback_data=ScanModeCallback(mode="manual").pack()),
                InlineKeyboardButton(text="Auto Scan", callback_data=ScanModeCallback(mode="auto").pack()),
            ]
        ]
    )
    text = (
        "<b>📠 Choose the scan mode:</b>\n"
        "⦁ <b>Manual Scan mode:</b> Scan one page at a time, placing your document on the scanner glass.\n"
        "⦁ <b>Auto Scan mode:</b> Scan many pages using automatic feeder (on top of the printer). Supports both-sides scan.\n"
    )
    message = (
        callback_message(callback_or_message) if isinstance(callback_or_message, CallbackQuery) else callback_or_message
    )
    msg = await message.answer(text, reply_markup=markup)
    await state.update_data(job_settings_message_id=msg.message_id)


@router.callback_query(ScanWork.settings_menu, ScanConfigureCallback.filter(F.menu == "mode"))
async def scan_options_mode(callback: CallbackQuery, state: PrinterFSMContext, bot: Bot):
    await callback.answer()
    await start_scan_mode_setup(callback, state, bot)


@router.callback_query(ScanWork.setup_mode, ScanModeCallback.filter())
async def apply_settings_mode(
    callback: CallbackQuery,
    callback_data: ScanModeCallback,
    state: PrinterFSMContext,
    bot: Bot,
    api_client: PrintersApi,
):
    from src.printers_bot.routers.scanning.scanning_tools import format_configure_message

    await callback.answer()
    data = await state.update_data(mode=callback_data.mode)
    await discard_job_settings_message(data, callback_message(callback), state, bot)
    assert "confirmation_message_id" in data
    scanner_status = await api_client.get_scanner_status(state.key.user_id, data.get("scanner"))
    text, markup = format_configure_message(data, scanner_status)
    await state.set_state(ScanWork.settings_menu)
    await bot.edit_message_text(
        text=text,
        chat_id=callback_message(callback).chat.id,
        message_id=data["confirmation_message_id"],
        reply_markup=markup,
    )
