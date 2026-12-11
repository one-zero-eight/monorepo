import datetime as dtm

from src.common_datetime import MOSCOW_TZ, moscow_now


def count_duration(start_time: dtm.datetime, end_time: dtm.datetime) -> float:
    duration = end_time - start_time
    seconds = duration.seconds
    minutes = seconds // 60
    hours = minutes / 60
    return hours


def is_sc_working(start_time: dtm.datetime, end_time: dtm.datetime) -> bool:
    booking_date = start_time.date()
    opens_at = dtm.datetime.combine(booking_date, dtm.time(7, 0))
    closes_at = dtm.datetime.combine(booking_date, dtm.time(22, 30))
    return opens_at <= start_time and end_time <= closes_at


def is_offset_correct(booking_date: dtm.datetime) -> bool:
    current_datetime = moscow_now()
    return 0 <= (booking_date.replace(tzinfo=MOSCOW_TZ) - current_datetime).days <= 7


def get_week_numbers(current_week: bool) -> tuple[int, ...]:
    today = moscow_now()

    offset = 0 if current_week else 7

    start_of_week = today - dtm.timedelta(days=today.weekday()) + dtm.timedelta(offset)

    current_week_dates = [start_of_week + dtm.timedelta(days=i) for i in range(7)]
    return tuple(date.day for date in current_week_dates)
