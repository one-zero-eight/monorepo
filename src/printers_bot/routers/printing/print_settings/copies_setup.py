from typing import Literal

from aiogram import Bot, F, Router, html
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from src.common_aiogram import callback_message
from src.printers_bot.api_client import PrintersApi
from src.printers_bot.fsm_context import PrinterFSMContext
from src.printers_bot.routers.printing.printing_states import PrintWork
from src.printers_bot.routers.printing.printing_tools import (
    MenuCallback,
    discard_job_settings_message,
    format_configure_message,
)

router = Router(name="copies_setup")


class CopiesActionCallback(CallbackData, prefix="copies_action"):
    action: Literal["cancel", "reset"]


async def start_copies_setup(callback_or_message: CallbackQuery | Message, state: PrinterFSMContext, bot: Bot):
    await state.set_state(PrintWork.setup_copies)

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✖️ Cancel", callback_data=CopiesActionCallback(action="cancel").pack()),
                InlineKeyboardButton(text="🔄 Reset to 1", callback_data=CopiesActionCallback(action="reset").pack()),
            ]
        ]
    )
    data = await state.get_data()
    assert "copies" in data

    message = (
        callback_message(callback_or_message) if isinstance(callback_or_message, CallbackQuery) else callback_or_message
    )
    msg = await message.answer(
        f"🔢 Send a {html.bold('new amount of copies')}\n\n"
        f"Current value: {html.bold(html.quote(data['copies']))}\n\n"
        f"Maximum value is {html.bold('50')} (we'll clamp)",
        reply_markup=keyboard,
    )
    await state.update_data(job_settings_message_id=msg.message_id)


@router.callback_query(PrintWork.settings_menu, MenuCallback.filter(F.menu == "copies"))
async def job_settings_copies(callback: CallbackQuery, state: PrinterFSMContext, bot: Bot):
    await callback.answer()
    await start_copies_setup(callback, state, bot)


@router.callback_query(PrintWork.setup_copies, CopiesActionCallback.filter())
async def handle_copies_action(
    callback: CallbackQuery,
    callback_data: CopiesActionCallback,
    state: PrinterFSMContext,
    bot: Bot,
    api_client: PrintersApi,
):
    await callback.answer()
    data = await state.get_data()
    await discard_job_settings_message(data, callback_message(callback), state, bot)
    await state.set_state(PrintWork.settings_menu)
    if callback_data.action == "reset":
        data = await state.update_data(copies="1")
        assert "confirmation_message_id" in data
        printer_status = await api_client.get_printer_status(state.key.user_id, data.get("printer"))
        caption, markup = format_configure_message(data, printer_status)
        await bot.edit_message_caption(
            caption=caption,
            chat_id=callback_message(callback).chat.id,
            message_id=data["confirmation_message_id"],
            reply_markup=markup,
        )


@router.message(PrintWork.setup_copies)
async def apply_settings_copies(message: Message, state: PrinterFSMContext, bot: Bot, api_client: PrintersApi):
    await message.delete()

    data = await state.get_data()
    if not message.text or not message.text.isdigit():
        assert "job_settings_message_id" in data
        assert "copies" in data
        await bot.edit_message_text(
            chat_id=message.chat.id,
            message_id=data["job_settings_message_id"],
            text=f"🔢 Incorrect format, we expect a {html.bold('digit')}\n\n"
            f"Current value: {html.bold(html.quote(data['copies']))}\n\n"
            f"Maximum value is {html.bold('50')} (we'll clamp)",
        )
        return
    await discard_job_settings_message(data, message, state, bot)
    copies = str(max(0, min(50, int(message.text))))
    data = await state.update_data(copies=copies)
    assert "confirmation_message_id" in data
    printer_status = await api_client.get_printer_status(state.key.user_id, data.get("printer"))
    caption, markup = format_configure_message(data, printer_status)
    await state.set_state(PrintWork.settings_menu)
    await bot.edit_message_caption(
        caption=caption,
        chat_id=message.chat.id,
        message_id=data["confirmation_message_id"],
        reply_markup=markup,
    )
