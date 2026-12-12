from aiogram import Bot, html
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from src.clients.printers import ApiError
from src.common_aiogram import callback_message
from src.logging_ import logger
from src.printers_bot.api_client import PrintersApi
from src.printers_bot.fsm_context import PrinterFSMContext
from src.printers_bot.routers.printing.printing_tools import (
    discard_job_settings_message,
    format_configure_message,
    format_printing_message,
)
from src.printers_bot.routers.tools import edit_message_text_anyway


class PrintWork(StatesGroup):
    settings_menu = State()

    setup_copies = State()
    setup_layout = State()
    setup_pages = State()
    setup_printer = State()
    setup_sides = State()

    printing = State()


async def gracefully_interrupt_printing_state(
    callback_or_message: CallbackQuery | Message, state: PrinterFSMContext, bot: Bot, api_client: PrintersApi
):
    current_state = await state.get_state()
    data = await state.get_data()
    message = (
        callback_message(callback_or_message) if isinstance(callback_or_message, CallbackQuery) else callback_or_message
    )

    if current_state in (
        PrintWork.settings_menu,
        PrintWork.setup_copies,
        PrintWork.setup_layout,
        PrintWork.setup_pages,
        PrintWork.setup_printer,
        PrintWork.setup_sides,
    ):
        await discard_job_settings_message(data, message, state, bot)
        if "confirmation_message_id" in data:
            printer_status = await api_client.get_printer_status(state.key.user_id, data["printer"])
            text, _ = format_configure_message(data, printer_status)
            await edit_message_text_anyway(
                data["confirmation_message_id"],
                f"{text}\n{html.italic('This job has expired 🕒')}",
                None,
                message.chat.id,
                bot,
            )
        if "filename" in data:
            try:
                await api_client.cancel_not_started_job(state.key.user_id, data["filename"])
            except ApiError as e:
                if e.status_code != 404:
                    raise
                logger.warning(f"Failed to find a file to delete: {e}")
    elif current_state == PrintWork.printing:
        if "job_id" in data:
            job_attributes = await api_client.check_job(state.key.user_id, data["job_id"])
            await api_client.cancel_job(state.key.user_id, data["job_id"])
            if "printer" in data and "confirmation_message_id" in data:
                printer = await api_client.get_printer(state.key.user_id, data["printer"])
                try:
                    caption = format_printing_message(data, printer, job_attributes, canceled_manually=True)
                    await bot.edit_message_caption(
                        caption=caption, chat_id=message.chat.id, message_id=data["confirmation_message_id"]
                    )
                except TelegramBadRequest:
                    pass
