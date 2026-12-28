import datetime as dtm
from types import SimpleNamespace

import pytest

from src import common_datetime
from src.common_datetime import MOSCOW_TZ, moscow_now, moscow_today


@pytest.mark.parametrize(
    ("instant", "expected"),
    [
        ("2030-01-06T20:00:00+00:00", "2030-01-06T23:00:00+03:00"),
        ("2030-01-06T22:00:00+00:00", "2030-01-07T01:00:00+03:00"),
    ],
)
def test_moscow_clock_and_date_do_not_use_the_process_timezone(
    instant: str, expected: str, monkeypatch: pytest.MonkeyPatch
):
    fixed_instant = dtm.datetime.fromisoformat(instant)

    class Clock:
        @classmethod
        def now(cls, tz: dtm.tzinfo) -> dtm.datetime:
            assert tz is MOSCOW_TZ
            return fixed_instant.astimezone(tz)

    monkeypatch.setattr(common_datetime, "dtm", SimpleNamespace(datetime=Clock))
    assert moscow_now().isoformat() == expected
    assert moscow_today() == dtm.date.fromisoformat(expected[:10])
