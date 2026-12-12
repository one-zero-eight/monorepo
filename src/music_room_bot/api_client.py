__all__ = ["MusicRoomApi", "MusicRoomUserApi"]

import datetime as dtm
from dataclasses import dataclass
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


@dataclass(frozen=True)
class MusicRoomApi:
    http: httpx.AsyncClient
    api_url: str

    def for_user(self, telegram_id: int) -> MusicRoomUserApi:
        headers = {TELEGRAM_ID_HEADER: str(telegram_id)}
        client = MusicRoomClient(self.http, self.api_url, headers=headers, timeout=TIMEOUT)
        return MusicRoomUserApi(client, telegram_id)

    async def export_users_for_receptionists(self) -> tuple[bytes, str]:
        client = MusicRoomClient(self.http, self.api_url, timeout=TIMEOUT)
        return await _export_users(client)


async def _export_users(client: MusicRoomClient) -> tuple[bytes, str]:
    async with client.stream_users_get_list_of_all_users() as stream:
        content = b"".join([chunk async for chunk in stream.iter_bytes()])
        filename = stream.filename
    if filename is None:
        raise ValueError("The exported list of users has no filename")
    return content, filename


@dataclass(frozen=True)
class MusicRoomUserApi:
    client: MusicRoomClient
    telegram_id: int

    async def start_registration(self) -> tuple[bool | None, str]:
        try:
            await self.client.auth_registration()
        except ApiError as error:
            if error.status_code in (400, 403):
                return None, "A user did not connect telegram to the account."
            if error.status_code == 409:
                return False, "A user is already registered."
            raise
        return True, "A user has been successfully registered."

    async def sync_telegram_alias(self, username: str) -> int | None:
        body = SyncTelegramAliasRequest(username=username)
        return await self.client.users_sync_telegram_alias(body)

    async def get_me(self) -> ViewUser | None:
        try:
            return await self.client.users_get_me()
        except ApiError as error:
            if error.status_code == 403:
                return None
            raise

    async def get_all_users(self) -> list[ViewUser]:
        return await self.client.users_get_all_users()

    async def get_user(
        self, telegram_id: int | None = None, email: str | None = None, alias: str | None = None
    ) -> ViewUser | None:
        try:
            return await self.client.users_get_user(telegram_id=telegram_id, email=email, alias=alias)
        except ApiError as error:
            if error.status_code == 404:
                return None
            raise

    async def fill_profile(self, name: str, alias: str) -> tuple[bool, str | None]:
        try:
            await self.client.users_fill_profile(FillUserProfile(name=name, alias=alias))
        except ApiError as error:
            if error.status_code not in (400, 403, 422):
                raise
            return False, "There was an error during filling profile."
        return True, None

    async def get_remaining_daily_hours(self, date: str) -> float:
        return await self.client.users_get_remaining_daily_hours(dtm.date.fromisoformat(date))

    async def get_remaining_weekly_hours(self, date: str) -> float:
        return await self.client.users_get_remaining_weekly_hours(dtm.date.fromisoformat(date))

    async def get_daily_bookings(self, date: str | None) -> list[dict[str, Any]]:
        day = dtm.date.fromisoformat(date) if date else moscow_today()
        bookings = await self.client.bookings_daily_bookings(day)
        return [booking.model_dump(mode="json") for booking in bookings]

    async def book(
        self,
        date: dtm.date,
        time_start: dtm.time,
        time_end: dtm.time,
    ) -> tuple[bool, Any]:
        body = CreateBooking(
            time_start=dtm.datetime.combine(date, time_start),
            time_end=dtm.datetime.combine(date, time_end),
        )
        try:
            booking = await self.client.bookings_create_booking(body)
        except ApiError as error:
            if error.status_code not in (400, 403, 409, 422):
                raise
            return False, _error_detail(error)
        return True, booking

    async def get_user_bookings(self) -> list[dict[str, Any]]:
        bookings = await self.client.bookings_get_my_bookings()
        return [booking.model_dump(mode="json") for booking in bookings]

    async def delete_booking(self, booking_id: int) -> bool:
        try:
            await self.client.bookings_delete_booking(booking_id)
        except ApiError as error:
            if error.status_code not in (403, 404):
                raise
            return False
        return True

    async def get_image_schedule(self, start_of_week: dtm.date) -> bytes:
        return await self.client.bookings_form_schedule(start_of_week=start_of_week)

    async def export_users(self) -> tuple[bytes, str] | None:
        try:
            return await _export_users(self.client)
        except ApiError as error:
            if error.status_code != 403:
                raise
            return None

    async def set_user_status(self, telegram_id: int, status: UserStatus) -> bool:
        try:
            await self.client.users_set_user_status(status, telegram_id=telegram_id)
        except ApiError as error:
            if error.status_code not in (403, 404):
                raise
            return False
        return True

    async def submit_still_using_answer(self, is_using_music_room: bool) -> bool:
        try:
            await self.client.users_set_is_using_music_room(is_using_music_room, telegram_id=self.telegram_id)
        except ApiError as error:
            if error.status_code not in (403, 404):
                raise
            return False
        return True
