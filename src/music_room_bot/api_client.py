__all__ = ["MusicRoomApi", "api_client"]

import datetime as dtm
from typing import Any

import httpx

from src.auth.service_to_service import ServiceToServiceAuth
from src.clients.music_room import (
    ApiError,
    CreateBooking,
    FillUserProfile,
    MusicRoomClient,
    SyncTelegramAliasRequest,
    UserStatus,
    ViewUser,
)
from src.common_config import ServiceToServiceSettings
from src.common_datetime import moscow_today
from src.inh_accounts_sdk import InNoHassleAccounts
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
    def __init__(self, integration: ServiceToServiceSettings) -> None:
        self.integration = integration
        self._http: httpx.AsyncClient | None = None
        self._client: MusicRoomClient | None = None

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None
            self._client = None

    def start(self, accounts: InNoHassleAccounts, *, http: httpx.AsyncClient | None = None) -> None:
        auth = ServiceToServiceAuth(accounts, self.integration, audience="music-room")
        self._http = http if http is not None else httpx.AsyncClient()
        self._http.auth = auth
        self._client = MusicRoomClient(self._http, auth.api_url, timeout=TIMEOUT)

    def client(self) -> MusicRoomClient:
        if self._client is None:
            raise RuntimeError("MusicRoomClient has not been started")
        return self._client

    async def start_registration(self, telegram_id: int) -> tuple[bool | None, str]:
        try:
            await self.client().auth_registration(x__telegram__user__id=telegram_id)
        except ApiError as error:
            if error.status_code in (400, 403):
                return None, "A user did not connect telegram to the account."
            if error.status_code == 409:
                return False, "A user is already registered."
            raise
        return True, "A user has been successfully registered."

    async def get_user_id(self, telegram_id: int) -> int | None:
        try:
            return await self.client().users_get_user_id(telegram_id=telegram_id, x__telegram__user__id=telegram_id)
        except ApiError:
            return None

    async def sync_telegram_alias(self, telegram_id: int, username: str) -> int | None:
        body = SyncTelegramAliasRequest(telegram_id=telegram_id, username=username)
        return await self.client().users_sync_telegram_alias(body, x__telegram__user__id=telegram_id)

    async def get_me(self, telegram_id: int) -> ViewUser | None:
        try:
            return await self.client().users_get_me(x__telegram__user__id=telegram_id)
        except ApiError:
            return None

    async def get_all_users(self, requester_tg_id: int) -> list[ViewUser]:
        try:
            return await self.client().users_get_all_users(x__telegram__user__id=requester_tg_id)
        except ApiError:
            return []

    async def get_user(
        self, requester_tg_id: int, telegram_id: int | None = None, email: str | None = None, alias: str | None = None
    ) -> ViewUser | None:
        try:
            return await self.client().users_get_user(
                telegram_id=telegram_id, email=email, alias=alias, x__telegram__user__id=requester_tg_id
            )
        except ApiError:
            return None

    async def fill_profile(self, telegram_id: int, name: str, alias: str) -> tuple[bool, str | None]:
        try:
            await self.client().users_fill_profile(
                FillUserProfile(name=name, alias=alias), x__telegram__user__id=telegram_id
            )
        except ApiError:
            return False, "There was an error during filling profile."
        return True, None

    async def get_remaining_daily_hours(self, telegram_id: int, date: str) -> float | None:
        try:
            return await self.client().users_get_remaining_daily_hours(
                dtm.date.fromisoformat(date), x__telegram__user__id=telegram_id
            )
        except ApiError:
            return None

    async def get_remaining_weekly_hours(self, telegram_id: int, date: str) -> float | None:
        try:
            return await self.client().users_get_remaining_weekly_hours(
                dtm.date.fromisoformat(date), x__telegram__user__id=telegram_id
            )
        except ApiError:
            return None

    async def get_daily_bookings(self, telegram_id: int, date: str | None) -> tuple[bool, list[dict[str, Any]] | None]:
        day = dtm.date.fromisoformat(date) if date else moscow_today()
        try:
            bookings = await self.client().bookings_daily_bookings(day, x__telegram__user__id=telegram_id)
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
            booking = await self.client().bookings_create_booking(body, x__telegram__user__id=telegram_id)
        except ApiError as error:
            return False, _error_detail(error)
        return True, booking

    async def get_user_bookings(self, telegram_id: int) -> list[dict[str, Any]] | None:
        try:
            bookings = await self.client().bookings_get_my_bookings(x__telegram__user__id=telegram_id)
        except ApiError:
            return None
        return [booking.model_dump(mode="json") for booking in bookings]

    async def delete_booking(self, booking_id: int, telegram_id: int) -> bool:
        try:
            await self.client().bookings_delete_booking(booking_id, x__telegram__user__id=telegram_id)
        except ApiError:
            return False
        return True

    async def get_image_schedule(self, start_of_week: dtm.date, telegram_id: int) -> bytes | None:
        try:
            return await self.client().bookings_form_schedule(
                start_of_week=start_of_week, x__telegram__user__id=telegram_id
            )
        except ApiError:
            return None

    async def _export_users(self, telegram_id: int | None) -> tuple[bytes, str] | None:
        try:
            export = (
                self.client().stream_s2s_get_list_of_all_users()
                if telegram_id is None
                else self.client().stream_users_get_list_of_all_users(x__telegram__user__id=telegram_id)
            )
            async with export as stream:
                content = b"".join([chunk async for chunk in stream.iter_bytes()])
                filename = stream.filename
        except ApiError:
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
            await self.client().users_set_user_status(
                status, telegram_id=telegram_id, x__telegram__user__id=requester_tg_id
            )
        except ApiError:
            return False
        return True

    async def submit_still_using_answer(self, telegram_id: int, is_using_music_room: bool) -> bool:
        try:
            await self.client().users_set_is_using_music_room(
                is_using_music_room, telegram_id=telegram_id, x__telegram__user__id=telegram_id
            )
        except ApiError:
            return False
        return True


api_client: MusicRoomApi = MusicRoomApi(settings.music_room_integration)
