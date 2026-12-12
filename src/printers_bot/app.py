from aiogram import Bot, html
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import ErrorEvent

from src.common_aiogram import CustomDispatcher, LogAllEventsMiddleware, create_session, user_api_middleware
from src.logging_ import logger
from src.printers_bot.config import settings
from src.printers_bot.fsm_context import PrinterFSMContextMiddleware
from src.printers_bot.middlewares import ChatActionMiddleware
from src.printers_bot.routers.globals import router as globals_router
from src.printers_bot.routers.printing.print_settings.copies_setup import router as print_copies_setup_router
from src.printers_bot.routers.printing.print_settings.layout_setup import router as print_layout_setup_router
from src.printers_bot.routers.printing.print_settings.pages_setup import router as print_pages_setup_router
from src.printers_bot.routers.printing.print_settings.printer_setup import router as print_printer_setup_router
from src.printers_bot.routers.printing.print_settings.sides_setup import router as print_sides_setup_router
from src.printers_bot.routers.printing.printing import router as printing_router
from src.printers_bot.routers.scanning.scan_settings.crop_setup import router as scan_crop_setup_router
from src.printers_bot.routers.scanning.scan_settings.mode_setup import router as scan_mode_setup_router
from src.printers_bot.routers.scanning.scan_settings.name_setup import router as scan_name_setup_router
from src.printers_bot.routers.scanning.scan_settings.quality_setup import router as scan_quality_setup_router
from src.printers_bot.routers.scanning.scan_settings.scanner_setup import router as scan_scanner_setup_router
from src.printers_bot.routers.scanning.scan_settings.sides_setup import router as scan_sides_setup_router
from src.printers_bot.routers.scanning.scanning import router as scanning_router
from src.printers_bot.routers.unauthenticated import router as unauthenticated_router
from src.printers_bot.shared_messages import usual_error_answer
from src.printers_bot.storage import create_storage

if settings.proxy_url:
    logger.info("Using proxy")
session = create_session(settings.proxy_url.get_secret_value() if settings.proxy_url else None)
bot = Bot(
    token=settings.bot_token.get_secret_value(),
    session=session,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)


async def unhandled_error(event: ErrorEvent):
    if event.exception.__class__ == TelegramBadRequest:
        return
    message = event.update.callback_query.message if event.update.callback_query else event.update.message
    if message is None:
        raise event.exception
    try:
        if usual_answer := await usual_error_answer(event):
            await message.reply(usual_answer, disable_web_page_preview=True)
        else:
            await message.reply(
                "Error 🙁\n\n"
                + html.bold("Try to send the file or /scan again\n")
                + "Use /start if the error persists"
                + (f"\n\n{html.spoiler(f'For developers: {event.exception}')}" if str(event.exception) else ""),
                disable_web_page_preview=True,
            )
    except TelegramBadRequest:
        await message.reply(
            "Unknown error ⚠️\n\n"
            + html.bold("Try to send the file or /scan again\n")
            + "Use /start if the error persists",
            disable_web_page_preview=True,
        )
    raise event.exception


def create_dispatcher() -> CustomDispatcher:
    dispatcher = CustomDispatcher(storage=create_storage())
    dispatcher.update.outer_middleware(user_api_middleware)
    printer_fsm_context_middleware = PrinterFSMContextMiddleware()
    dispatcher.message.outer_middleware(printer_fsm_context_middleware)
    dispatcher.callback_query.outer_middleware(printer_fsm_context_middleware)
    log_all_events_middleware = LogAllEventsMiddleware()
    dispatcher.message.middleware(log_all_events_middleware)
    dispatcher.callback_query.middleware(log_all_events_middleware)
    chat_action_middleware = ChatActionMiddleware()
    dispatcher.message.middleware(chat_action_middleware)
    dispatcher.callback_query.middleware(chat_action_middleware)
    dispatcher.error()(unhandled_error)

    for router in (
        unauthenticated_router,
        globals_router,
        printing_router,
        scanning_router,
        print_printer_setup_router,
        print_copies_setup_router,
        print_layout_setup_router,
        print_pages_setup_router,
        print_sides_setup_router,
        scan_scanner_setup_router,
        scan_mode_setup_router,
        scan_quality_setup_router,
        scan_sides_setup_router,
        scan_crop_setup_router,
        scan_name_setup_router,
    ):
        dispatcher.include_router(router)
    return dispatcher
