import datetime as dtm

from aiogram import F, types
from aiogram.filters import Command
from aiogram.fsm.state import any_state
from aiogram.types import Message
from aiogram.utils.i18n import gettext as _

from src.common_aiogram import accessible_message, event_user
from src.common_datetime import MOSCOW_TZ, moscow_now
from src.music_room_bot import constants
from src.music_room_bot.api_client import MusicRoomApi
from src.music_room_bot.routers.booking import router
from src.music_room_bot.routers.booking.callback_data import MyBookingsCallbackData


@router.message(any_state, Command("my_bookings"))
@router.message(any_state, (F.text == constants.my_bookings_message) | (F.text == constants.my_bookings_message_en))
async def show_my_bookings(message: Message, api_client: MusicRoomApi):
    bookings = await api_client.get_user_bookings(event_user(message).id)
    if bookings is None:
        raise ValueError("Bookings are not available")
    # only future bookings
    bookings = [
        entry
        for entry in bookings
        if moscow_now() < dtm.datetime.fromisoformat(entry["time_end"]).replace(tzinfo=MOSCOW_TZ)
    ]

    if not bookings:
        await message.answer(_("You don't have active bookings."))
    else:
        bookings = [_get_pretty_datetime(entry) for entry in bookings]
        await message.answer(
            _("Your active bookings:"),
            reply_markup=await _create_inline_keyboard(bookings),
        )


async def _create_inline_keyboard(bookings: list[dict]):
    keyboard = [[]]

    for booking in bookings:
        button1_text = f"{booking['time_start']}-{booking['time_end'][-5:]}"
        button2_text = "❌"

        button1 = types.InlineKeyboardButton(
            text=button1_text,
            callback_data=MyBookingsCallbackData(id=booking["id"], key="none").pack(),
        )
        button2 = types.InlineKeyboardButton(
            text=button2_text,
            callback_data=MyBookingsCallbackData(id=booking["id"], key="cancel").pack(),
        )

        keyboard.append([button1, button2])

    return types.InlineKeyboardMarkup(inline_keyboard=keyboard)


@router.callback_query(MyBookingsCallbackData.filter(F.key == "cancel"))
async def handle_delete_callback(
    callback_query: types.CallbackQuery, callback_data: MyBookingsCallbackData, api_client: MusicRoomApi
):
    booking_id = callback_data.id
    if booking_id is None:
        raise ValueError("Callback data has no booking ID")
    response = await api_client.delete_booking(booking_id, callback_query.from_user.id)
    if response:
        await callback_query.answer(text=_("You have successfully cancel the booking"))
        reply_markup = accessible_message(callback_query).reply_markup
        if reply_markup is None:
            return
        inline_keyboard = reply_markup.inline_keyboard
        edited = False
        for i, row in enumerate(inline_keyboard):
            for j, button in enumerate(row):
                if button.callback_data == callback_data.pack():
                    inline_keyboard[i][j] = types.InlineKeyboardButton(
                        text=_("Cancelled"),
                        callback_data=MyBookingsCallbackData(id=booking_id, key="none").pack(),
                    )
                    edited = True
                    break
        if edited:
            await accessible_message(callback_query).edit_reply_markup(
                reply_markup=types.InlineKeyboardMarkup(inline_keyboard=inline_keyboard)
            )

    else:
        await callback_query.answer(text=_("No such booking found"))


@router.callback_query(MyBookingsCallbackData.filter(F.key == "none"))
async def handle_none_callback(callback_query: types.CallbackQuery):
    await callback_query.answer()


def _get_pretty_datetime(data):
    for key in ["time_start", "time_end"]:
        date_object = dtm.datetime.fromisoformat(data[key])
        data[key] = date_object.strftime("%b %d %H:%M")
    return data
