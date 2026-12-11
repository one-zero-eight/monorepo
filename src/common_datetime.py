"""Explicit Moscow clocks, independent of the host or container timezone."""

import datetime as dtm
from zoneinfo import ZoneInfo

MOSCOW_TZ = ZoneInfo("Europe/Moscow")


def moscow_now() -> dtm.datetime:
    return dtm.datetime.now(MOSCOW_TZ)


def moscow_today() -> dtm.date:
    return moscow_now().date()
