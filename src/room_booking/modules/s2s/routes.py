"""Read a user's calendar for Schedule."""

import datetime as dtm
from typing import Annotated

from fastapi import APIRouter, Path

from src.accounts_runtime import AccountsDep
from src.auth.scopes import ACCOUNTS_ID_PATTERN
from src.room_booking.dependencies import S2SDep
from src.room_booking.modules.bookings import operations
from src.room_booking.modules.bookings.schemas import Booking

router = APIRouter(prefix="/s2s", tags=["Room Booking S2S"])


@router.get("/user/{user_id}/bookings", responses={502: {"description": "Accounts request failed"}})
async def get_user_bookings(
    accounts: AccountsDep,
    _: S2SDep,
    user_id: Annotated[str, Path(pattern=f"^{ACCOUNTS_ID_PATTERN}$")],
    start: dtm.datetime | None = None,
    end: dtm.datetime | None = None,
) -> list[Booking]:
    return await operations.get_user_bookings(accounts, user_id, start, end)
