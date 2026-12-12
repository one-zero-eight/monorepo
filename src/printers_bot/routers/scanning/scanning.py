import asyncio
import time as tm
from functools import partial
from typing import get_args

from aiogram import Bot, F, Router, flags
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, StateFilter
from aiogram.fsm.state import default_state
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InputMediaDocument,
    Message,
)

from src.clients.printers import ApiError, ScanningOptions
from src.common_aiogram import accessible_message, callback_message
from src.printers_bot.api_client import PrintersApi
from src.printers_bot.entry_filters import CallbackFromConfirmationMessageFilter
from src.printers_bot.fsm_context import PrinterFSMContext
from src.printers_bot.interrupts import gracefully_interrupt_state
from src.printers_bot.routers.printing.printing_tools import discard_job_settings_message
from src.printers_bot.routers.scanning.scan_settings.crop_setup import start_scan_crop_setup
from src.printers_bot.routers.scanning.scan_settings.mode_setup import start_scan_mode_setup
from src.printers_bot.routers.scanning.scan_settings.quality_setup import start_quality_setup
from src.printers_bot.routers.scanning.scan_settings.scanner_setup import start_scanner_setup
from src.printers_bot.routers.scanning.scan_settings.sides_setup import start_scan_sides_setup
from src.printers_bot.routers.scanning.scanning_states import ScanWork, gracefully_interrupt_scanning_state
from src.printers_bot.routers.scanning.scanning_tools import (
    ScanConfigureCallback,
    ScanningPausedCallback,
    format_configure_message,
    format_scanning_message,
    format_scanning_paused_message,
)
from src.printers_bot.routers.tools import (
    cancel_expiring,
    edit_message_text_anyway,
    ensure_same_structural_message,
    make_expiring,
)
from src.printers_bot.shared_messages import go_to_default_state

router = Router(name="scanning")


@router.message(Command("scan"))
async def command_scan_handler(message: Message, state: PrinterFSMContext, bot: Bot, api_client: PrintersApi):
    await gracefully_interrupt_state(message, state, bot, api_client=api_client)
    await state.set_state(ScanWork.settings_menu)

    data = await state.update_data(quality="300", scan_sides="false", crop="false")
    if "mode" not in data:
        data = await state.update_data(mode=None)
    scanner = await api_client.get_scanner(state.key.user_id, data.get("scanner"))
    if scanner:
        data = await state.update_data(scanner=scanner.name)
    else:
        data.pop("scanner", None)

    scanner_status = await api_client.get_scanner_status(state.key.user_id, data.get("scanner"))
    text, markup = format_configure_message(data, scanner_status)
    msg = await message.answer(text, reply_markup=markup if all((data.get("scanner"), data.get("mode"))) else None)
    data = await state.update_data(confirmation_message_id=msg.message_id)
    await make_expiring(msg)

    if data.get("scanner") is None:
        await start_scanner_setup(message, state, bot, api_client=api_client)
    elif data["mode"] is None:
        await start_scan_mode_setup(message, state, bot)


@router.callback_query(CallbackFromConfirmationMessageFilter(), ScanConfigureCallback.filter(F.menu == "cancel"))
async def scan_options_cancel(callback: CallbackQuery, state: PrinterFSMContext, bot: Bot, api_client: PrintersApi):
    await callback.answer()
    await cancel_expiring(callback_message(callback))
    data = await state.get_data()
    await discard_job_settings_message(data, callback_message(callback), state, bot)
    await gracefully_interrupt_scanning_state(callback, state, bot, api_client=api_client)
    await go_to_default_state(callback, state)


@router.callback_query(CallbackFromConfirmationMessageFilter(), ScanConfigureCallback.filter(F.menu == "start"))
@flags.chat_action(ChatAction.UPLOAD_DOCUMENT)
async def start_new_scan_handler(
    callback: CallbackQuery,
    state: PrinterFSMContext,
    bot: Bot,
    pretending_callback_message: Message | None = None,
    *,
    api_client: PrintersApi,
):
    data = await state.update_data(scan_server_name=None, scan_result_pages_count=None, scan_name=None)
    await discard_job_settings_message(data, pretending_callback_message or callback_message(callback), state, bot)
    await continue_scan_handler(callback, state, pretending_callback_message, api_client=api_client)


@router.callback_query(CallbackFromConfirmationMessageFilter(), ScanningPausedCallback.filter(F.menu == "scan-more"))
@flags.chat_action(ChatAction.UPLOAD_DOCUMENT)
async def continue_scan_handler(
    callback: CallbackQuery,
    state: PrinterFSMContext,
    pretending_callback_message: Message | None = None,
    *,
    api_client: PrintersApi,
):
    message: Message = pretending_callback_message or accessible_message(callback)
    await callback.answer()
    await cancel_expiring(callback_message(callback))
    await state.set_state(ScanWork.scanning)
    data = await state.get_data()
    text = format_scanning_message(data, None, "starting")
    edited = await edit_message_text_anyway(message, text)
    assert isinstance(edited, Message)
    message = edited
    scanner_status = await api_client.get_scanner_status(state.key.user_id, data.get("scanner"))
    assert scanner_status is not None
    scanning_options = ScanningOptions(
        sides="false" if data["mode"] == "manual" else data.get("scan_sides", "false"),
        quality=data["quality"],
        input_source="Platen" if data["mode"] == "manual" else "Adf",
        crop=data["crop"],
    )

    # start scanning
    try:
        scan_job_id = await api_client.start_manual_scan(state.key.user_id, scanner_status.scanner, scanning_options)
        data = await state.update_data(scan_job_id=scan_job_id)
    except ApiError as e:
        if e.status_code == 503:
            await message.answer("Scanner is busy. Try pressing Cancel button on the device and try again.")
            if data.get("scan_server_name"):
                await state.set_state(ScanWork.pause_menu)
                text, markup = format_scanning_paused_message(data, scanner_status)
            else:
                await state.set_state(ScanWork.settings_menu)
                text, markup = format_configure_message(data, scanner_status)
            await edit_message_text_anyway(message, text, markup)
            return
        raise

    scanning_result = asyncio.create_task(
        api_client.wait_and_merge_manual_scan(
            state.key.user_id, scanner_status.scanner, scan_job_id, data.get("scan_server_name")
        )
    )

    # Set the maximum wait time
    max_wait_time = 60

    # Status monitoring loop
    iteration = 0
    start_time = tm.monotonic()

    while tm.monotonic() - start_time < max_wait_time:
        iteration += 1

        # Return if the job was changed (user sent a new document or /scan)
        try:
            await ensure_same_structural_message(message, "confirmation_message_id", state)
        except TelegramBadRequest:
            await scanning_result
            await api_client.cancel_manual_scan(state.key.user_id, scanner_status.scanner, data["scan_job_id"])
            return
        # Return if the job was canceled
        if (await state.get_state()) == default_state:
            await scanning_result
            await api_client.cancel_manual_scan(state.key.user_id, scanner_status.scanner, data["scan_job_id"])
            return

        text = format_scanning_message(data, scanner_status, "scanning", iteration)
        edited = await edit_message_text_anyway(message, text)
        assert isinstance(edited, Message)
        message = edited

        if scanning_result.done():
            if not (scanning_result := await scanning_result):
                return
            break

        # Sleep for one second before next check
        await asyncio.sleep(1)
    else:
        await message.answer("Scanner is busy. Try pressing Cancel button on the device and try again.")
        if data.get("scan_server_name"):
            await state.set_state(ScanWork.pause_menu)
            text, markup = format_scanning_paused_message(data, scanner_status)
        else:
            await state.set_state(ScanWork.settings_menu)
            text, markup = format_configure_message(data, scanner_status)
        await edit_message_text_anyway(message, text, markup)
        return

    await api_client.cancel_manual_scan(state.key.user_id, scanner_status.scanner, data["scan_job_id"])
    data = await state.update_data(
        scan_server_name=scanning_result.filename,
        scan_result_pages_count=scanning_result.page_count,
    )

    # update the confirmation message
    file = await api_client.get_scanned_file(state.key.user_id, scanning_result.filename)
    display_filename = data.get("scan_name") or "scan.pdf"
    input_file = BufferedInputFile(file, filename=display_filename)
    text, markup = format_scanning_paused_message(data, scanner_status)
    await make_expiring(message)
    await message.edit_media(media=InputMediaDocument(media=input_file, caption=text), reply_markup=markup)
    await state.set_state(ScanWork.pause_menu)


@router.callback_query(CallbackFromConfirmationMessageFilter(), ScanningPausedCallback.filter(F.menu == "scan-new"))
@flags.chat_action(ChatAction.UPLOAD_DOCUMENT)
async def send_new_started_scan_confirmation_message_handler(
    callback: CallbackQuery, state: PrinterFSMContext, bot: Bot, api_client: PrintersApi
):
    data = await state.update_data(scan_server_name=None, scan_result_pages_count=None, scan_name=None)
    scanner_status = await api_client.get_scanner_status(state.key.user_id, data.get("scanner"))
    caption, markup = format_scanning_paused_message(data, scanner_status, is_finished=True)
    await edit_message_text_anyway(accessible_message(callback), caption, markup)
    text = format_scanning_message(data, scanner_status, "starting")
    msg = await callback_message(callback).answer(text)
    await state.update_data(confirmation_message_id=msg.message_id)
    await start_new_scan_handler(callback, state, bot, msg, api_client=api_client)


@router.callback_query(CallbackFromConfirmationMessageFilter(), ScanningPausedCallback.filter(F.menu == "remove-last"))
async def scanning_paused_remove_last_handler(
    callback: CallbackQuery,
    callback_data: ScanningPausedCallback,
    state: PrinterFSMContext,
    bot: Bot,
    api_client: PrintersApi,
):
    await callback.answer()
    await cancel_expiring(callback_message(callback))
    await state.set_state(ScanWork.scanning)

    data = await state.get_data()
    await discard_job_settings_message(data, callback_message(callback), state, bot)
    assert "confirmation_message_id" in data

    prev_filename = data.get("scan_server_name")
    if not prev_filename:
        await callback_message(callback).answer("No scanned files found")
        return
    scanning_result = await api_client.remove_last_page_manual_scan(state.key.user_id, prev_filename)
    data = await state.update_data(
        scan_server_name=scanning_result.filename,
        scan_result_pages_count=scanning_result.page_count,
    )
    assert "confirmation_message_id" in data

    # Send file
    file = await api_client.get_scanned_file(state.key.user_id, scanning_result.filename)
    display_filename = data.get("scan_name") or "scan.pdf"
    input_file = BufferedInputFile(file, filename=display_filename)
    scanner_status = await api_client.get_scanner_status(state.key.user_id, data.get("scanner"))
    text, markup = format_scanning_paused_message(data, scanner_status)
    await make_expiring(accessible_message(callback))
    await accessible_message(callback).edit_media(
        media=InputMediaDocument(media=input_file, caption=text), reply_markup=markup
    )
    await state.set_state(ScanWork.pause_menu)


@router.callback_query(CallbackFromConfirmationMessageFilter(), ScanningPausedCallback.filter(F.menu == "finish"))
async def scanning_paused_finish_handler(
    callback: CallbackQuery, state: PrinterFSMContext, bot: Bot, api_client: PrintersApi
):
    await callback.answer()
    await cancel_expiring(callback_message(callback))
    data = await state.get_data()
    await discard_job_settings_message(data, callback_message(callback), state, bot)
    assert "confirmation_message_id" in data
    if "scan_server_name" in data:
        assert data["scan_server_name"] is not None
        await api_client.delete_scanned_file(state.key.user_id, data["scan_server_name"])

    scanner_status = await api_client.get_scanner_status(state.key.user_id, data.get("scanner"))
    caption, markup = format_scanning_paused_message(data, scanner_status, is_finished=True)
    await go_to_default_state(callback, state)
    await edit_message_text_anyway(accessible_message(callback), caption, markup)


@router.callback_query(
    ~StateFilter(ScanWork.settings_menu), CallbackFromConfirmationMessageFilter(), ScanConfigureCallback.filter()
)
async def switch_settings_option(
    callback: CallbackQuery,
    callback_data: ScanConfigureCallback,
    state: PrinterFSMContext,
    bot: Bot,
    api_client: PrintersApi,
):
    await callback.answer()
    await discard_job_settings_message(await state.get_data(), callback_message(callback), state, bot)
    await [
        start_scan_mode_setup,
        partial(start_scanner_setup, api_client=api_client),
        start_quality_setup,
        start_scan_sides_setup,
        start_scan_crop_setup,
    ][get_args(ScanConfigureCallback.model_fields["menu"].annotation).index(callback_data.menu)](callback, state, bot)
