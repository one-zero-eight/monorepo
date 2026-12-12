__all__ = ["MusicRoomApi"]

import datetime as dtm
from typing import Any

import httpx

from src.auth.scopes import TELEGRAM_ID_HEADER
from src.clients.music_room import (
    ApiError,
    CreateBooking,
    FillUserProfile,
    MusicRoomClient,
    SyncTelegramAliasRequest,
    UserStatus,
    ViewUser,
)
from src.common_datetime import moscow_today

TIMEOUT = 5.0


def _error_detail(error: ApiError) -> Any:
    response = error.response
    if response is None:
        return error.raw_body
    try:
        return response.json().get("detail")
    except ValueError:
        return error.raw_body


class MusicRoomApi:
    def __init__(self, http: httpx.AsyncClient, api_url: str) -> None:
        self.http = http
        self.api_url = api_url

    def _for_user(self, telegram_id: int | None) -> MusicRoomClient:
        headers = {TELEGRAM_ID_HEADER: str(telegram_id)} if telegram_id is not None else None
        return MusicRoomClient(self.http, self.api_url, headers=headers, timeout=TIMEOUT)

    async def start_registration(self, telegram_id: int) -> tuple[bool | None, str]:
        try:
            await self._for_user(telegram_id).auth_registration()
        except ApiError as error:
            if error.status_code in (400, 403):
                return None, "A user did not connect telegram to the account."
            if error.status_code == 409:
                return False, "A user is already registered."
            raise
        return True, "A user has been successfully registered."

    async def sync_telegram_alias(self, telegram_id: int, username: str) -> int | None:
        body = SyncTelegramAliasRequest(username=username)
        return await self._for_user(telegram_id).users_sync_telegram_alias(body)

    async def get_me(self, telegram_id: int) -> ViewUser | None:
        try:
            return await self._for_user(telegram_id).users_get_me()
        except ApiError as error:
            if error.status_code == 403:
                return None
            raise

    async def get_all_users(self, requester_tg_id: int) -> list[ViewUser]:
        return await self._for_user(requester_tg_id).users_get_all_users()

    async def get_user(
        self, requester_tg_id: int, telegram_id: int | None = None, email: str | None = None, alias: str | None = None
    ) -> ViewUser | None:
        try:
            return await self._for_user(requester_tg_id).users_get_user(
                telegram_id=telegram_id, email=email, alias=alias
            )
        except ApiError as error:
            if error.status_code == 404:
                return None
            raise

    async def fill_profile(self, telegram_id: int, name: str, alias: str) -> tuple[bool, str | None]:
        try:
            await self._for_user(telegram_id).users_fill_profile(FillUserProfile(name=name, alias=alias))
        except ApiError as error:
            if error.status_code not in (400, 403, 422):
                raise
            return False, "There was an error during filling profile."
        return True, None

    async def get_remaining_daily_hours(self, telegram_id: int, date: str) -> float:
        return await self._for_user(telegram_id).users_get_remaining_daily_hours(dtm.date.fromisoformat(date))

    async def get_remaining_weekly_hours(self, telegram_id: int, date: str) -> float:
        return await self._for_user(telegram_id).users_get_remaining_weekly_hours(dtm.date.fromisoformat(date))

    async def get_daily_bookings(self, telegram_id: int, date: str | None) -> list[dict[str, Any]]:
        day = dtm.date.fromisoformat(date) if date else moscow_today()
        bookings = await self._for_user(telegram_id).bookings_daily_bookings(day)
        return [booking.model_dump(mode="json") for booking in bookings]

    async def book(
        self,
        telegram_id: int,
        date: dtm.date,
        time_start: dtm.time,
        time_end: dtm.time,
    ) -> tuple[bool, Any]:
        body = CreateBooking(
            time_start=dtm.datetime.combine(date, time_start),
            time_end=dtm.datetime.combine(date, time_end),
        )
        try:
            booking = await self._for_user(telegram_id).bookings_create_booking(body)
        except ApiError as error:
            if error.status_code not in (400, 403, 409, 422):
                raise
            return False, _error_detail(error)
        return True, booking

    async def get_user_bookings(self, telegram_id: int) -> list[dict[str, Any]]:
        bookings = await self._for_user(telegram_id).bookings_get_my_bookings()
        return [booking.model_dump(mode="json") for booking in bookings]

    async def delete_booking(self, booking_id: int, telegram_id: int) -> bool:
        try:
            await self._for_user(telegram_id).bookings_delete_booking(booking_id)
        except ApiError as error:
            if error.status_code not in (403, 404):
                raise
            return False
        return True

    async def get_image_schedule(self, start_of_week: dtm.date, telegram_id: int) -> bytes:
        return await self._for_user(telegram_id).bookings_form_schedule(start_of_week=start_of_week)

    async def _export_users(self, telegram_id: int | None) -> tuple[bytes, str] | None:
        try:
            async with self._for_user(telegram_id).stream_users_get_list_of_all_users() as stream:
                content = b"".join([chunk async for chunk in stream.iter_bytes()])
                filename = stream.filename
        except ApiError as error:
            if telegram_id is None or error.status_code != 403:
                raise
            return None
        if filename is None:
            raise ValueError("The exported list of users has no filename")
        return content, filename

    async def export_users(self, telegram_id: int) -> tuple[bytes, str] | None:
        return await self._export_users(telegram_id)

    async def export_users_for_receptionists(self) -> tuple[bytes, str] | None:
        return await self._export_users(None)

    async def set_user_status(self, requester_tg_id: int, telegram_id: int, status: UserStatus) -> bool:
        try:
            await self._for_user(requester_tg_id).users_set_user_status(status, telegram_id=telegram_id)
        except ApiError as error:
            if error.status_code not in (403, 404):
                raise
            return False
        return True

    async def submit_still_using_answer(self, telegram_id: int, is_using_music_room: bool) -> bool:
        try:
            await self._for_user(telegram_id).users_set_is_using_music_room(
                is_using_music_room, telegram_id=telegram_id
            )
        except ApiError as error:
            if error.status_code not in (403, 404):
                raise
            return False
        return True
