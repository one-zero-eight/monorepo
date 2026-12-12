import datetime as dtm
from collections.abc import Callable
from typing import TypedDict

from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram_dialog import DialogManager, DialogProtocol
from aiogram_dialog.api.internal import RawKeyboard
from aiogram_dialog.widgets.common import WhenCondition
from aiogram_dialog.widgets.kbd import Keyboard

from src.common_datetime import moscow_now, moscow_today


class Booking(TypedDict):
    id: int
    user_id: int
    user_alias: str | None
    time_start: str
    time_end: str


class TimeRangeWidget(Keyboard):
    """
    Widget for time selection: 07:00, 07:30, 08:00, ...
    """

    def reset(self, manager: DialogManager):
        self.set_widget_data(manager, [])

    def get_all_time_points(self) -> list[dtm.time]:
        return self.timepoints

    def get_end_time_points(self, start_time: dtm.time, hours: float) -> list[dtm.time]:
        if hours <= 0:
            return []

        timepoints = self.get_all_time_points()
        start_index = timepoints.index(start_time)
        _date = moscow_today()
        start_datetime = dtm.datetime.combine(_date, start_time)
        until_excluding = len(timepoints)

        for i in range(start_index, len(timepoints)):
            diff = dtm.datetime.combine(_date, timepoints[i]) - start_datetime
            if diff.total_seconds() / 3600 > hours:
                until_excluding = i
                break

        return timepoints[start_index:until_excluding]

    def get_already_booked_timepoints(
        self, daily_bookings: list[Booking], reverse: bool = False
    ) -> dict[dtm.time, Booking]:
        already_booked_timepoints: dict[dtm.time, Booking] = {}
        for timeslot in self.timepoints:
            for booking in daily_bookings:
                time_start = dtm.datetime.fromisoformat(booking["time_start"])
                time_end = dtm.datetime.fromisoformat(booking["time_end"])

                if not reverse and time_start.time() <= timeslot < time_end.time():
                    already_booked_timepoints[timeslot] = booking
                    break
                if reverse and time_start.time() < timeslot <= time_end.time():
                    already_booked_timepoints[timeslot] = booking
                    break
        return already_booked_timepoints

    def get_blocked_timepoints(self, selected_time: dtm.time | None, daily_bookings: list[Booking]) -> list[dtm.time]:
        blocked_timepoints = []

        for i, timepoint in enumerate(self.timepoints):
            for booking in daily_bookings:
                booking_start_time = dtm.datetime.fromisoformat(booking["time_start"]).time()
                booking_end_time = dtm.datetime.fromisoformat(booking["time_end"]).time()
                if selected_time is None:
                    if booking_start_time <= timepoint < booking_end_time:
                        blocked_timepoints.append(timepoint)
                        break
                elif not (
                    (booking_start_time < selected_time and booking_end_time <= selected_time)
                    or (booking_start_time >= timepoint and booking_end_time > timepoint)
                ):
                    blocked_timepoints.append(timepoint)
                    break

        return blocked_timepoints

    async def _render_keyboard(self, data: dict, manager: DialogManager) -> RawKeyboard:
        # get chosen (only first and last) timeslots
        endpoint_time_selected = self.get_selected_time_points(manager)
        remaining_daily_hours = data["remaining_daily_hours"]
        daily_bookings: list[Booking] = data["daily_bookings"]

        if len(endpoint_time_selected) == 0:
            # first click (select start time of booking)
            already_booked_timepoints = self.get_already_booked_timepoints(daily_bookings)
            available_timepoints_to_select = self.get_all_time_points() if remaining_daily_hours else []
            blocked_timepoints = self.get_blocked_timepoints(None, daily_bookings)
        elif len(endpoint_time_selected) == 1:
            # second click (select end time of booking)
            start_time = endpoint_time_selected[0]
            already_booked_timepoints = self.get_already_booked_timepoints(daily_bookings, reverse=True)
            available_timepoints_to_select = self.get_end_time_points(start_time, remaining_daily_hours)
            blocked_timepoints = self.get_blocked_timepoints(start_time, daily_bookings)
        elif len(endpoint_time_selected) == 2:
            # third click (remove end time of booking)
            already_booked_timepoints = self.get_already_booked_timepoints(daily_bookings, reverse=True)
            available_timepoints_to_select = []
            blocked_timepoints = []
        else:
            raise ValueError(f"Unexpected time selection: {endpoint_time_selected}")

        # render keyboard
        keyboard_builer = InlineKeyboardBuilder()

        selected_date_string: str = manager.dialog_data["selected_date"]
        selected_date = dtm.date.fromisoformat(selected_date_string)
        timeslots = self.timepoints

        # do not show past timeslots
        if selected_date == moscow_today():
            timeslots = list(filter(lambda x: moscow_now().time() <= x, self.timepoints))

        none_callback_data = self._item_callback_data("None")
        current_user = manager.event.from_user if isinstance(manager.event, Message | CallbackQuery) else None
        current_username = current_user.username if current_user else None
        room_was_booked_for_10pm = False
        booker_of_room_for_10pm = None
        for timepoint in timeslots:
            time_text = timepoint.strftime("%H:%M")
            time_callback_data = self._item_callback_data(time_text)

            available = timepoint in available_timepoints_to_select
            "available for selection; does take into account only remaining daily hours"
            blocked = timepoint in blocked_timepoints
            "timepoints that are blocked by already booked timepoints"
            already_selected = timepoint in endpoint_time_selected
            booked_by_someone = timepoint in already_booked_timepoints

            if already_selected:
                if timepoint == endpoint_time_selected[0]:
                    text = f"{time_text} -"
                elif timepoint == endpoint_time_selected[-1]:
                    text = f"- {time_text}"
                else:
                    raise ValueError(f"Unexpected selected time point: {timepoint}")
                keyboard_builer.button(text=text, callback_data=time_callback_data)
            elif available and not blocked and (timepoint.hour, timepoint.minute) != (22, 30):
                keyboard_builer.button(text=time_text, callback_data=time_callback_data)
            elif booked_by_someone:
                booking = already_booked_timepoints[timepoint]

                if timepoint.hour == 22 and timepoint.minute == 00:
                    room_was_booked_for_10pm = True
                    booker_of_room_for_10pm = booking["user_alias"]

                booked_by_alias = booking["user_alias"]
                if not booked_by_alias:
                    keyboard_builer.button(text="🔴", callback_data=none_callback_data)
                elif booked_by_alias == current_username:
                    keyboard_builer.button(text="🟢", callback_data=none_callback_data)
                else:
                    keyboard_builer.button(text="🔴", url=f"https://t.me/{booked_by_alias}")
            elif timepoint.hour == 22 and timepoint.minute == 30:
                if room_was_booked_for_10pm:
                    if not booker_of_room_for_10pm:
                        keyboard_builer.button(text="🔴", callback_data=none_callback_data)
                    elif booker_of_room_for_10pm == current_username:
                        keyboard_builer.button(text="🟢", callback_data=none_callback_data)
                    else:
                        keyboard_builer.button(text="🔴", url=f"https://t.me/{booker_of_room_for_10pm}")
                elif available and not blocked:
                    keyboard_builer.button(text=time_text, callback_data=time_callback_data)
                else:
                    keyboard_builer.button(
                        text=" ",
                        callback_data=self._item_callback_data("None"),
                    )
            else:
                keyboard_builer.button(
                    text=" ",
                    callback_data=self._item_callback_data("None"),
                )
        return [[*row] for row in keyboard_builer.export()]

    async def _process_item_callback(
        self,
        callback: CallbackQuery,
        data: str,
        dialog: DialogProtocol,
        manager: DialogManager,
    ) -> bool:
        """
        Process callback from item
        :param callback: callback
        :param data: callback data
        :param dialog: dialog
        :param manager: dialog manager
        :return: True if processed
        """
        widget_data = self.get_widget_data(manager, [])

        if data == "None":
            if widget_data:
                self.set_widget_data(manager, [])
                return True
            return False
        clicked_timepoint = data

        # add or remove timeslot

        endpoint_timepoints = self.get_widget_data(manager, [])

        if data == "22:30" and not endpoint_timepoints:
            await callback.answer("Music Room can be booked till 22:30 only!", True)
            return False

        if clicked_timepoint in endpoint_timepoints:
            endpoint_timepoints.remove(clicked_timepoint)
        else:
            endpoint_timepoints.append(clicked_timepoint)
        for i in range(len(endpoint_timepoints)):
            if isinstance(endpoint_timepoints[i], dtm.time):
                endpoint_timepoints[i] = endpoint_timepoints[i].isoformat()
        self.set_widget_data(manager, endpoint_timepoints)
        return True

    def get_selected_time_points(self, manager: DialogManager) -> list[dtm.time]:
        endpoint_time_selected = self.get_widget_data(manager, [])
        endpoint_time_selected = [dtm.time.fromisoformat(x) for x in endpoint_time_selected]
        return endpoint_time_selected

    def __init__(
        self,
        timepoints: list[dtm.time] | Callable[..., list[dtm.time]],
        id: str | None = None,
        when: WhenCondition = None,
    ):
        super().__init__(id=id, when=when)
        self._timepoints = timepoints

    @property
    def timepoints(self) -> list[dtm.time]:
        if isinstance(self._timepoints, list):
            return self._timepoints
        return self._timepoints()
