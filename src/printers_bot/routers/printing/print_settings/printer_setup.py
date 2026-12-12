import asyncio
from collections.abc import Sequence
from typing import assert_never

from aiogram import Bot, F, Router, html
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from src.clients.printers import Printer, PrinterStatus
from src.common_aiogram import callback_message
from src.printers_bot.api_client import PrintersApi
from src.printers_bot.fsm_context import PrinterFSMContext
from src.printers_bot.routers.printing.printing_states import PrintWork
from src.printers_bot.routers.printing.printing_tools import (
    MenuCallback,
    PrinterCallback,
    discard_job_settings_message,
    format_configure_message,
    format_printer_name,
)
from src.printers_bot.routers.tools import ensure_same_structural_message

router = Router(name="printer_choice")


async def start_printer_setup(
    callback_or_message: CallbackQuery | Message, state: PrinterFSMContext, bot: Bot, api_client: PrintersApi
):
    await state.set_state(PrintWork.setup_printer)

    text = f"🖨📠 Choose {html.bold('the printer')}"
    message = (
        callback_message(callback_or_message) if isinstance(callback_or_message, CallbackQuery) else callback_or_message
    )
    printers = await api_client.get_printers_list(state.key.user_id)
    msg = await message.answer(text, reply_markup=printers_keyboard(printers))
    await state.update_data(job_settings_message_id=msg.message_id)

    asyncio.create_task(
        update_printer_statuses(
            msg,
            printers,
            state,
            api_client=api_client,
        )
    )


async def update_printer_statuses(
    job_settings_message: Message, printers: list[Printer], state: PrinterFSMContext, api_client: PrintersApi
):
    printers_or_statuses: dict[str, PrinterStatus | Printer] = {}
    for elem in printers:
        printers_or_statuses[elem.cups_name] = elem
    tasks = [api_client.get_printer_status(state.key.user_id, printer.cups_name) for printer in printers]
    for task in asyncio.as_completed(tasks):
        await ensure_same_structural_message(job_settings_message, "job_settings_message_id", state)
        status = await task
        printers_or_statuses[status.printer.cups_name] = status
        new_reply_markup = printers_keyboard(list(printers_or_statuses.values()))
        await ensure_same_structural_message(job_settings_message, "job_settings_message_id", state)
        await job_settings_message.edit_reply_markup(reply_markup=new_reply_markup)


def printers_keyboard(statuses_and_printers: Sequence[PrinterStatus | Printer]) -> InlineKeyboardMarkup:
    keyboard = InlineKeyboardBuilder()
    for status_or_printer in statuses_and_printers:
        if isinstance(status_or_printer, PrinterStatus):
            button = InlineKeyboardButton(
                text=format_printer_name(status_or_printer),
                callback_data=PrinterCallback(cups_name=status_or_printer.printer.cups_name).pack(),
            )
        elif isinstance(status_or_printer, Printer):
            button = InlineKeyboardButton(
                text=status_or_printer.display_name,
                callback_data=PrinterCallback(cups_name=status_or_printer.cups_name).pack(),
            )
        else:
            assert_never(status_or_printer)
        keyboard.row(button)
    return keyboard.as_markup()


@router.callback_query(PrintWork.settings_menu, MenuCallback.filter(F.menu == "printer"))
async def job_settings_printer(callback: CallbackQuery, state: PrinterFSMContext, bot: Bot, api_client: PrintersApi):
    await callback.answer()
    await start_printer_setup(callback, state, bot, api_client=api_client)


@router.callback_query(PrintWork.setup_printer, PrinterCallback.filter())
async def apply_settings_printer(
    callback: CallbackQuery, callback_data: PrinterCallback, state: PrinterFSMContext, bot: Bot, api_client: PrintersApi
):
    printer_cups_name = callback_data.cups_name
    printer = await api_client.get_printer(state.key.user_id, printer_cups_name)
    data = await state.get_data()
    await discard_job_settings_message(data, callback_message(callback), state, bot)
    if printer is None:  # Wrong callback.data, no such printer exist now
        await callback.answer("Printer not found")
        return
    data = await state.update_data(printer=printer.cups_name)
    assert "printer" in data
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
