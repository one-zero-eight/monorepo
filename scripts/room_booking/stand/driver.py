"""How the stand sends bookings to Outlook: the room-booking BMP repository in this process,
the same code that serves `/bmp/*` and that Schedule Assistant calls through it."""

import asyncio
import datetime as dtm
from typing import Literal

from pydantic import BaseModel

from scripts.room_booking.stand.run import PlannedBooking
from src.room_booking.config_schema import Room
from src.room_booking.modules.bmp.schemas import BmpCreateRequest, BmpDeleted, BmpDeleteRequest
from src.room_booking.modules.bookings.recurrence import Weekday, WeeklyUntilPattern
from src.room_booking.modules.bookings.tz_utils import to_msk

type Scope = Literal["series", "occurrence"]


class CreateOutcome(BaseModel):
    error: str | None = None
    existed: bool = False
    uid: str | None = None
    outlook_booking_id: str | None = None


def weekly_pattern(booking: PlannedBooking) -> WeeklyUntilPattern | None:
    if booking.occurrences == 1:
        return None
    start = to_msk(booking.start)
    return WeeklyUntilPattern(
        weekday=Weekday(start.strftime("%A").lower()),
        start_date=start.date(),
        until_date=start.date() + dtm.timedelta(weeks=booking.occurrences - 1),
    )


class Driver:
    def __init__(self, room: Room, participant_emails: list[str]) -> None:
        from src.room_booking.config import settings
        from src.room_booking.modules.bmp.repository import BmpRepository

        exchange = settings.exchange
        self.room = room
        self.participant_emails = participant_emails
        self.repository = BmpRepository(
            exchange.ews_endpoint, exchange.bmp.username, exchange.bmp.password.get_secret_value()
        )

    async def create(self, bookings: list[PlannedBooking]) -> list[CreateOutcome]:
        requests = [
            BmpCreateRequest(
                operation_id=booking.operation_id,
                room_id=self.room.id,
                title=booking.title,
                start=booking.start,
                end=booking.end,
                recurrence=weekly_pattern(booking),
                participant_emails=self.participant_emails,
            )
            for booking in bookings
        ]
        created = await asyncio.to_thread(self.repository.create, requests)
        return [
            CreateOutcome(
                error=result.error, existed=result.existed, uid=result.uid, outlook_booking_id=result.booking_id
            )
            for result in created
        ]

    async def cancel(self, booking: PlannedBooking, scope: Scope, occurrence: int) -> BmpDeleted:
        if booking.outlook_booking_id is None:
            raise RuntimeError(f"{booking.key}: item id is unknown")
        request = BmpDeleteRequest(
            booking_id=booking.outlook_booking_id,
            occurrence_start=booking.window(occurrence)[0] if scope == "occurrence" else None,
        )
        [deleted] = await asyncio.to_thread(self.repository.delete, [request])
        return deleted

    async def bulk_delete(self, bookings: list[PlannedBooking]) -> list[BmpDeleted]:
        requests = [BmpDeleteRequest(booking_id=str(booking.outlook_booking_id)) for booking in bookings]
        return await asyncio.to_thread(self.repository.delete, requests)
