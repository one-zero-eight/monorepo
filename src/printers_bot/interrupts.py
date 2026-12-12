from aiogram import Bot
from aiogram.types import CallbackQuery, Message

from src.logging_ import logger
from src.printers_bot.api_client import PrintersUserApi
from src.printers_bot.fsm_context import PrinterFSMContext
from src.printers_bot.routers.printing.printing_states import gracefully_interrupt_printing_state
from src.printers_bot.routers.scanning.scanning_states import gracefully_interrupt_scanning_state

UNINTERRUPTIBLE_STATES = []


async def gracefully_interrupt_state(
    callback_or_message: CallbackQuery | Message, state: PrinterFSMContext, bot: Bot, api: PrintersUserApi
):
    try:
        await gracefully_interrupt_printing_state(callback_or_message, state, bot, api=api)
        await gracefully_interrupt_scanning_state(callback_or_message, state, bot, api=api)
    except Exception as e:  # noqa: BLE001 # interrupting the previous job must not block the new one
        logger.error(f"Error gracefully interrupting state: {e}", exc_info=True)
