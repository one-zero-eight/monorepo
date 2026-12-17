import asyncio
from typing import Literal

from aiogram import Bot, html
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import GetMe
from aiogram.types import InaccessibleMessage, InlineKeyboardMarkup, Message

from src.logging_ import logger
from src.printers_bot.fsm_context import PrinterFSMContext

expiration_tasks: set[asyncio.Task[None]] = set()
message_expiration_time = 5 * 60 * 60


def button_text_align_left(string: str) -> str:
    return string + " " * (100 - len(string)) + "."


async def ensure_same_structural_message(
    structural_message: Message,
    fsm_message_id: Literal["confirmation_message_id", "job_settings_message_id"],
    state: PrinterFSMContext,
):
    """Interrupt the handler (as a Telegram request error) if the user started another job meanwhile."""
    data = await state.get_data()
    if data.get(fsm_message_id) != structural_message.message_id:
        if fsm_message_id == "confirmation_message_id":
            logger.warning("The confirmation message was changed")
            await mark_as_expired(structural_message, True)
            await cancel_expiring(structural_message)
        raise TelegramBadRequest(GetMe(), "")


async def make_expiring(message: Message):
    task = asyncio.create_task(mark_as_expired(message), name=str(message.message_id))
    expiration_tasks.add(task)
    task.add_done_callback(expiration_tasks.remove)


async def cancel_expiring(message: Message | InaccessibleMessage):
    for elem in expiration_tasks:
        if elem.get_name() == str(message.message_id):
            elem.cancel()
            return


async def mark_as_expired(message: Message, immediately: bool = False):
    await asyncio.sleep(0 if immediately else message_expiration_time)
    await edit_message_text_anyway(
        message_or_id=message, text=f"{message.caption or message.text}\n{html.italic('This job has expired 🕒')}"
    )


async def edit_message_text_anyway(
    message_or_id: Message | int,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    chat_id: int | None = None,
    bot: Bot | None = None,
) -> Message | bool | None:
    after_edits = None
    if isinstance(message_or_id, Message):
        try:
            after_edits = await message_or_id.edit_caption(caption=text, reply_markup=reply_markup)
        except TelegramBadRequest:
            try:
                after_edits = await message_or_id.edit_text(text=text, reply_markup=reply_markup)
            except TelegramBadRequest:
                pass
    elif bot is not None:
        try:
            after_edits = await bot.edit_message_caption(
                chat_id=chat_id, message_id=message_or_id, caption=text, reply_markup=reply_markup
            )
        except TelegramBadRequest:
            try:
                after_edits = await bot.edit_message_text(
                    chat_id=chat_id, message_id=message_or_id, text=text, reply_markup=reply_markup
                )
            except TelegramBadRequest:
                pass
    return after_edits
