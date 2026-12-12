from typing import Literal

from aiogram import Bot, F, Router, html
from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from src.common_aiogram import callback_message
from src.printers_bot.api_client import PrintersApi
from src.printers_bot.fsm_context import PrinterFSMContext
from src.printers_bot.routers.printing.printing_states import PrintWork
from src.printers_bot.routers.printing.printing_tools import (
    MenuCallback,
    discard_job_settings_message,
    format_configure_message,
)

router = Router(name="sides_setup")


class SidesCallback(CallbackData, prefix="sides"):
    sides: Literal["one-sided", "two-sided-long-edge"]


async def start_sides_setup(callback_or_message: CallbackQuery | Message, state: PrinterFSMContext, bot: Bot):
    message = (
        callback_message(callback_or_message) if isinstance(callback_or_message, CallbackQuery) else callback_or_message
    )
    await state.set_state(PrintWork.setup_sides)
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="One side", callback_data=SidesCallback(sides="one-sided").pack()),
                InlineKeyboardButton(
                    text="Both sides", callback_data=SidesCallback(sides="two-sided-long-edge").pack()
                ),
            ]
        ]
    )
    msg = await message.answer(
        f"🌚🌝 Set {html.bold('paper sides')}",
        reply_markup=markup,
    )
    await state.update_data(job_settings_message_id=msg.message_id)


@router.callback_query(PrintWork.settings_menu, MenuCallback.filter(F.menu == "sides"))
async def job_settings_sides(callback: CallbackQuery, state: PrinterFSMContext, bot: Bot):
    await callback.answer()
    await start_sides_setup(callback, state, bot)


@router.callback_query(PrintWork.setup_sides, SidesCallback.filter())
async def apply_settings_sides(
    callback: CallbackQuery, callback_data: SidesCallback, state: PrinterFSMContext, bot: Bot, api_client: PrintersApi
):
    data = await state.update_data(sides=callback_data.sides)
    await discard_job_settings_message(data, callback_message(callback), state, bot)
    assert "confirmation_message_id" in data
    printer_status = await api_client.get_printer_status(state.key.user_id, data.get("printer"))
    caption, markup = format_configure_message(data, printer_status)
    await state.set_state(PrintWork.settings_menu)
    await bot.edit_message_caption(
        caption=caption,
        chat_id=callback_message(callback).chat.id,
        message_id=data["confirmation_message_id"],
        reply_markup=markup,
    )
