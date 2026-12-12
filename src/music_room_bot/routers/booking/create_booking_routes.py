import datetime as dtm
from typing import Any

from aiogram import F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import any_state
from aiogram.types import CallbackQuery, Message, User
from aiogram.utils.i18n import gettext as _
from aiogram_dialog import ChatEvent, Dialog, DialogManager, StartMode, Window
from aiogram_dialog.widgets.common import Whenable
from aiogram_dialog.widgets.kbd import Back, Button, Cancel, Group, ManagedCalendar, Row
from aiogram_dialog.widgets.text import Const

from src.clients.music_room import UserStatus
from src.common_aiogram import callback_message, event_user
from src.common_datetime import moscow_today
from src.music_room_bot import constants
from src.music_room_bot.api_client import MusicRoomApi
from src.music_room_bot.constants import ban_message
from src.music_room_bot.i18n import I18NFormat
from src.music_room_bot.routers.booking import router
from src.music_room_bot.routers.booking.states import CreateBookingStates
from src.music_room_bot.routers.booking.widgets.calendar import CustomCalendar
from src.music_room_bot.routers.booking.widgets.time_range import TimeRangeWidget
from src.music_room_bot.routers.registration import RegistrationStates
from src.music_room_bot.validators import is_russian_name


@router.message(any_state, Command("create_booking"))
@router.message(
    any_state, (F.text == constants.create_booking_message) | (F.text == constants.create_booking_message_en)
)
async def start_booking(_message: Message, dialog_manager: DialogManager, state: FSMContext, api_client: MusicRoomApi):
    user = await api_client.get_me(event_user(_message).id)
    if user is None:
        raise ValueError("Registered user is not found in the Music Room API")
    if user.status == UserStatus.BANNED:
        await _message.answer(str(ban_message).format(support_contact=constants.support_contact))
        return
    if not is_russian_name(user.name):
        await state.set_state(RegistrationStates.russian_name_requested)
        await _message.answer(
            _(
                "To create a booking, please first write your full name (first and last name) "
                "in Russian, using Cyrillic letters only."
            )
        )
        return
    await dialog_manager.start(
        CreateBookingStates.choose_date,
        mode=StartMode.NEW_STACK,
    )


async def on_date_selected(
    _event: ChatEvent,
    _widget: ManagedCalendar,
    dialog_manager: DialogManager,
    selected_date: dtm.date,
):
    dialog_manager.dialog_data["selected_date"] = selected_date.isoformat()
    await dialog_manager.next()


async def on_time_confirmed(callback: CallbackQuery, _button: Button, dialog_manager: DialogManager):
    api_client: MusicRoomApi = dialog_manager.middleware_data["api_client"]
    date_string: str = dialog_manager.dialog_data["selected_date"]
    date = dtm.date.fromisoformat(date_string)

    chosen_timeslots = time_selection_widget.get_selected_time_points(dialog_manager)

    if len(chosen_timeslots) != 2:
        await callback_message(callback).answer(_("You must choose both start and end time"))
        return
    start, end = chosen_timeslots
    success, error = await api_client.book(callback.from_user.id, date, start, end)

    if success:
        date_text = date.strftime("%B %d")
        timeslot_text = f"{start.isoformat(timespec='minutes')} - {end.isoformat(timespec='minutes')}"
        text = _("You have successfully booked on <b>{date}, {timeslot}</b>.").format(
            date=date_text, timeslot=timeslot_text
        )
        await callback_message(callback).answer(text, parse_mode="HTML")
        await dialog_manager.done()
    else:
        await callback_message(callback).answer(_("Error occurred: {error}").format(error=error))
        time_selection_widget.reset(dialog_manager)
        await dialog_manager.switch_to(CreateBookingStates.choose_date)


async def clear_selection(callback: CallbackQuery, _button: Button, dialog_manager: DialogManager):
    time_selection_widget.reset(dialog_manager)


def generate_timeslots(start_time: dtm.time, end_time: dtm.time, interval: int) -> list[dtm.time]:
    """
    Generate timeslots from start_time to end_time with interval
    :param start_time: start time
    :param end_time: end time
    :param interval: interval in minutes
    :return: list of timeslots
    """
    timeslots = []
    current_time = start_time
    while current_time <= end_time:
        timeslots.append(current_time)
        current_time = (dtm.datetime.combine(moscow_today(), current_time) + dtm.timedelta(minutes=interval)).time()
    return timeslots


date_selection = Window(
    I18NFormat("Select-date"),
    CustomCalendar(id="calendar", on_click=on_date_selected),
    Cancel(Const("❌")),
    state=CreateBookingStates.choose_date,
)

time_selection_widget = TimeRangeWidget(
    timepoints=generate_timeslots(dtm.time(7, 0), dtm.time(22, 30), 30),
    id="time_selection",
)


async def getter_for_time_selection(dialog_manager: DialogManager, event_from_user: User, **_kwargs) -> dict:
    api_client: MusicRoomApi = dialog_manager.middleware_data["api_client"]
    dialog_data: dict = dialog_manager.dialog_data
    date: str = dialog_data["selected_date"]
    data: dict[str, Any] = {"selected_date": date}
    daily_hours = await api_client.get_remaining_daily_hours(event_from_user.id, date)
    weekly_hours = await api_client.get_remaining_weekly_hours(event_from_user.id, date)
    if daily_hours is None or weekly_hours is None:
        raise ValueError("Remaining hours are not available")
    hours = min(daily_hours, weekly_hours)
    data["remaining_daily_hours"] = hours
    data["remaining_daily_hours_hours"] = int(hours)
    data["remaining_daily_hours_minutes"] = int((hours - data["remaining_daily_hours_hours"]) * 60)
    user = await api_client.get_me(event_from_user.id)
    data["status_of_user"] = "???" if user is None else user.status
    hours_per_day, hours_per_week = None, None
    if data["status_of_user"] == "free":
        hours_per_day = 2
        hours_per_week = 4
    elif data["status_of_user"] == "middle":
        hours_per_day = 3
        hours_per_week = 8
    elif data["status_of_user"] == "senior":
        hours_per_day = 4
        hours_per_week = 10
    elif data["status_of_user"] == "lord":
        hours_per_day = 15
        hours_per_week = 150
    data["hours_per_day"] = hours_per_day
    data["hours_per_week"] = hours_per_week
    data["selected_date"] = dialog_data["selected_date"]
    _, data["daily_bookings"] = await api_client.get_daily_bookings(event_from_user.id, date)
    return data


def show_done_condition(
    data: dict,
    widget: Whenable,
    manager: DialogManager,
) -> bool:
    selected_timepoints = len(time_selection_widget.get_widget_data(manager, []))
    return selected_timepoints == 2


time_selection = Window(
    I18NFormat("Select-time-slot"),
    Group(time_selection_widget, width=4),
    Row(
        Back(Const("🔙"), on_click=clear_selection),
        Button(Const("✅"), id="done", on_click=on_time_confirmed, when=show_done_condition),
    ),
    getter=getter_for_time_selection,
    state=CreateBookingStates.choose_time,
    parse_mode="HTML",
)

dialog = Dialog(date_selection, time_selection)

router.include_router(dialog)
