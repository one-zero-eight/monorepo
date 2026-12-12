import asyncio
import datetime as dtm

from aiogram import Bot, F, Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.state import any_state
from aiogram.types import BufferedInputFile
from aiogram.utils.i18n import gettext as _

from src.common_aiogram import accessible_message, callback_message, event_user
from src.common_datetime import moscow_today
from src.logging_ import logger
from src.music_room_bot import constants
from src.music_room_bot.api_client import MusicRoomApi

router = Router(name="schedule")


class ImageScheduleCallbackData(CallbackData, prefix="schedule"):
    key: str


def get_image_schedule_kb() -> types.InlineKeyboardMarkup:
    image_schedule_kb = types.InlineKeyboardMarkup(
        inline_keyboard=[
            [
                types.InlineKeyboardButton(
                    text=_("Next week"),
                    callback_data=ImageScheduleCallbackData(key="next_week").pack(),
                ),
            ]
        ]
    )
    return image_schedule_kb


@router.message(any_state, Command("image_schedule"))
@router.message(
    any_state, (F.text == constants.image_schedule_message) | (F.text == constants.image_schedule_message_en)
)
async def get_image_schedule(message: types.Message, api_client: MusicRoomApi):
    start_of_week = get_start_of_week()
    image_bytes = await api_client.get_image_schedule(start_of_week, event_user(message).id)
    if image_bytes is None:
        raise ValueError("Schedule image is not available")
    photo = BufferedInputFile(image_bytes, "schedule.png")
    await message.answer(_("Sending image for the current week..."))
    await message.answer_photo(photo=photo)
    await asyncio.sleep(0.1)
    await message.answer(
        text=_("Do you want to see bookings for the next week?"),
        reply_markup=get_image_schedule_kb(),
    )


def get_start_of_week(current_week=True):
    today = moscow_today()

    if not current_week:
        today += dtm.timedelta(days=7)

    days_until_monday = today.weekday() - 0

    start_of_week = today - dtm.timedelta(days=days_until_monday)

    return start_of_week


@router.callback_query(ImageScheduleCallbackData.filter(F.key))
async def get_image_schedule_for_current_week(callback: types.CallbackQuery, bot: Bot, api_client: MusicRoomApi):
    await callback.answer()
    choice = callback.data
    chat_id = callback.from_user.id
    start_of_week = get_start_of_week(choice == "schedule:current_week")
    image_bytes = await api_client.get_image_schedule(start_of_week, callback.from_user.id)
    if image_bytes is None:
        raise ValueError("Schedule image is not available")
    photo = BufferedInputFile(image_bytes, "schedule.png")
    if choice == "schedule:current_week":
        await callback_message(callback).answer(_("Sending image for the current week..."))
    else:
        await callback_message(callback).answer(_("Sending image for the next week..."))
    await bot.send_photo(chat_id=chat_id, photo=photo)
    try:
        await accessible_message(callback).delete()
    except TelegramBadRequest as e:
        logger.error(str(e))
