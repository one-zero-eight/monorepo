"""
Music Room API calls of the bot through the generated `src.clients.music_room` client.

Requests on behalf of a Telegram user are authorized with `<telegram_id>:<bot_token>`, other requests with the bot token.
"""

__all__ = ["MusicRoomApi", "api_client"]

import datetime as dtm
from typing import Any

import httpx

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
from src.music_room_bot.config import settings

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
    def __init__(self, api_url: str, bot_token: str):
        self._api_url = api_url
        self._bot_token = bot_token
        self._http = httpx.AsyncClient()

    async def aclose(self) -> None:
        await self._http.aclose()

    def _client(self, telegram_id: int | None = None) -> MusicRoomClient:
        token = self._bot_token if telegram_id is None else f"{telegram_id}:{self._bot_token}"
        return MusicRoomClient(
            self._http,
            self._api_url,
            credentials={"Bearer": token},
            # Public schedule endpoints have no OpenAPI security requirement; retain the bot's original headers.
            headers={"Authorization": f"Bearer {token}"},
            timeout=TIMEOUT,
        )

    async def start_registration(self, telegram_id: int) -> tuple[bool | None, str]:
        try:
            await self._client(telegram_id).auth_registration(telegram_id)
        except ApiError as error:
            if error.status_code == 400:
                return None, "A user did not connect telegram to the account."
            if error.status_code == 409:
                return False, "A user with the provided telegram is already registered."
            raise
        return True, "A user has been successfully registered."

    async def get_user_id(self, telegram_id: int) -> int | None:
        try:
            return await self._client().users_get_user_id(telegram_id=telegram_id)
        except ApiError:
            return None

    async def sync_telegram_alias(self, telegram_id: int, username: str) -> int | None:
        body = SyncTelegramAliasRequest(telegram_id=telegram_id, username=username)
        return await self._client().users_sync_telegram_alias(body)

    async def get_me(self, telegram_id: int) -> ViewUser | None:
        try:
            return await self._client(telegram_id).users_get_me()
        except ApiError:
            return None

    async def get_all_users(self, requester_tg_id: int) -> list[ViewUser]:
        try:
            return await self._client(requester_tg_id).users_get_all_users()
        except ApiError:
            return []

    async def get_user(
        self, requester_tg_id: int, telegram_id: int | None = None, email: str | None = None, alias: str | None = None
    ) -> ViewUser | None:
        try:
            return await self._client(requester_tg_id).users_get_user(telegram_id=telegram_id, email=email, alias=alias)
        except ApiError:
            return None

    async def fill_profile(self, telegram_id: int, name: str, alias: str) -> tuple[bool, str | None]:
        try:
            await self._client(telegram_id).users_fill_profile(FillUserProfile(name=name, alias=alias))
        except ApiError:
            return False, "There was an error during filling profile."
        return True, None

    async def get_remaining_daily_hours(self, telegram_id: int, date: str) -> float | None:
        try:
            return await self._client(telegram_id).users_get_remaining_daily_hours(dtm.date.fromisoformat(date))
        except ApiError:
            return None

    async def get_remaining_weekly_hours(self, telegram_id: int, date: str) -> float | None:
        try:
            return await self._client(telegram_id).users_get_remaining_weekly_hours(dtm.date.fromisoformat(date))
        except ApiError:
            return None

    async def get_daily_bookings(self, date: str | None) -> tuple[bool, list[dict[str, Any]] | None]:
        day = dtm.date.fromisoformat(date) if date else moscow_today()
        try:
            bookings = await self._client().bookings_daily_bookings(day)
        except ApiError:
            return False, None
        return True, [booking.model_dump(mode="json") for booking in bookings]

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
            booking = await self._client(telegram_id).bookings_create_booking(body)
        except ApiError as error:
            return False, _error_detail(error)
        return True, booking

    async def get_user_bookings(self, telegram_id: int) -> list[dict[str, Any]] | None:
        try:
            bookings = await self._client(telegram_id).bookings_get_my_bookings()
        except ApiError:
            return None
        return [booking.model_dump(mode="json") for booking in bookings]

    async def delete_booking(self, booking_id: int, telegram_id: int) -> bool:
        try:
            await self._client(telegram_id).bookings_delete_booking(booking_id)
        except ApiError:
            return False
        return True

    async def get_image_schedule(self, start_of_week: dtm.date, from_user_id: int) -> bytes | None:
        try:
            return await self._client().bookings_form_schedule(start_of_week=start_of_week, from_user_id=from_user_id)
        except ApiError:
            return None

    async def _export_users(self, client: MusicRoomClient, as_bot: bool) -> tuple[bytes, str] | None:
        try:
            async with client.stream_users_get_list_of_all_users(as_bot=as_bot) as stream:
                content = b"".join([chunk async for chunk in stream.iter_bytes()])
                filename = stream.filename
        except ApiError:
            return None
        if filename is None:
            raise ValueError("The exported list of users has no filename")
        return content, filename

    async def export_users(self, telegram_id: int) -> tuple[bytes, str] | None:
        return await self._export_users(self._client(telegram_id), as_bot=False)

    async def export_users_as_bot(self) -> tuple[bytes, str] | None:
        return await self._export_users(self._client(), as_bot=True)

    async def set_user_status_as_bot(self, telegram_id: int, status: UserStatus) -> bool:
        try:
            await self._client().users_set_user_status(status, telegram_id=telegram_id, as_bot=True)
        except ApiError:
            return False
        return True

    async def submit_still_using_answer(self, telegram_id: int, is_using_music_room: bool) -> bool:
        try:
            await self._client(telegram_id).users_set_is_using_music_room(is_using_music_room, telegram_id=telegram_id)
        except ApiError:
            return False
        return True


api_client: MusicRoomApi = MusicRoomApi(settings.api_url, settings.bot_token.get_secret_value())
