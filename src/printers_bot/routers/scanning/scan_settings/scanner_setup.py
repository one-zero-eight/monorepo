import asyncio
from collections.abc import Sequence
from typing import assert_never

from aiogram import Bot, F, Router, html
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from src.clients.printers import Scanner, ScannerStatus
from src.common_aiogram import callback_message
from src.printers_bot.api_client import PrintersApi
from src.printers_bot.fsm_context import PrinterFSMContext
from src.printers_bot.routers.printing.printing_tools import discard_job_settings_message
from src.printers_bot.routers.scanning.scan_settings.mode_setup import start_scan_mode_setup
from src.printers_bot.routers.scanning.scanning_states import ScanWork
from src.printers_bot.routers.scanning.scanning_tools import ScanConfigureCallback, ScannerCallback, format_scanner_name
from src.printers_bot.routers.tools import ensure_same_structural_message

router = Router(name="scanner_setup")


async def start_scanner_setup(
    callback_or_message: CallbackQuery | Message, state: PrinterFSMContext, bot: Bot, api_client: PrintersApi
):
    await state.set_state(ScanWork.setup_scanner)

    message = (
        callback_message(callback_or_message) if isinstance(callback_or_message, CallbackQuery) else callback_or_message
    )
    scanners = await api_client.get_scanners_list(state.key.user_id)
    msg = await message.answer(f"🖨📠 Choose {html.bold('the scanner')}", reply_markup=scanners_keyboard(scanners))
    await state.update_data(job_settings_message_id=msg.message_id)

    asyncio.create_task(update_scanner_statuses(msg, scanners, state, api_client=api_client))


async def update_scanner_statuses(
    job_settings_message: Message, scanners: list[Scanner], state: PrinterFSMContext, api_client: PrintersApi
):
    scanners_or_statuses: dict[str, ScannerStatus | Scanner] = {}
    for elem in scanners:
        scanners_or_statuses[elem.name] = elem
    tasks = [api_client.get_scanner_status(state.key.user_id, scanner.name) for scanner in scanners]
    for task in asyncio.as_completed(tasks):
        await ensure_same_structural_message(job_settings_message, "job_settings_message_id", state)
        status = await task
        assert status is not None
        scanners_or_statuses[status.scanner.name] = status
        new_reply_markup = scanners_keyboard(list(scanners_or_statuses.values()))
        await ensure_same_structural_message(job_settings_message, "job_settings_message_id", state)
        await job_settings_message.edit_reply_markup(reply_markup=new_reply_markup)


def scanners_keyboard(statuses_and_scanners: Sequence[ScannerStatus | Scanner]) -> InlineKeyboardMarkup:
    keyboard = InlineKeyboardBuilder()
    for status_or_scanner in statuses_and_scanners:
        if isinstance(status_or_scanner, ScannerStatus):
            button = InlineKeyboardButton(
                text=format_scanner_name(status_or_scanner),
                callback_data=ScannerCallback(name=status_or_scanner.scanner.name).pack(),
            )
        elif isinstance(status_or_scanner, Scanner):
            button = InlineKeyboardButton(
                text=status_or_scanner.display_name, callback_data=ScannerCallback(name=status_or_scanner.name).pack()
            )
        else:
            assert_never(status_or_scanner)
        keyboard.row(button)
    return keyboard.as_markup()


@router.callback_query(ScanWork.settings_menu, ScanConfigureCallback.filter(F.menu == "scanner"))
async def scan_options_scanner(callback: CallbackQuery, state: PrinterFSMContext, bot: Bot, api_client: PrintersApi):
    await callback.answer()
    await start_scanner_setup(callback, state, bot, api_client=api_client)


@router.callback_query(ScanWork.setup_scanner, ScannerCallback.filter())
async def apply_settings_scanner(
    callback: CallbackQuery, callback_data: ScannerCallback, state: PrinterFSMContext, bot: Bot, api_client: PrintersApi
):
    from src.printers_bot.routers.scanning.scanning_tools import format_configure_message

    await callback.answer()
    scanner = await api_client.get_scanner(state.key.user_id, callback_data.name)
    data = await state.get_data()
    await discard_job_settings_message(data, callback_message(callback), state, bot)
    if scanner is None:
        await callback_message(callback).answer("Scanner not found")
        return

    data = await state.update_data(scanner=scanner.name)
    assert "confirmation_message_id" in data
    scanner_status = await api_client.get_scanner_status(state.key.user_id, data.get("scanner"))
    text, markup = format_configure_message(data, scanner_status)
    if data.get("mode") is not None:
        await state.set_state(ScanWork.settings_menu)
    else:
        # Start mode choice
        await start_scan_mode_setup(callback, state, bot)
    await bot.edit_message_text(
        text=text,
        chat_id=callback_message(callback).chat.id,
        message_id=data["confirmation_message_id"],
        reply_markup=markup if data.get("mode") is not None else None,
    )
