"""
Typed FSM context of the Printers bot.

Handlers receive `PrinterFSMContext` instead of aiogram's `FSMContext` as `state`: it exposes the same
storage operations, typed with `FSMData`. The stored dictionary format is unchanged.

API actor identity comes from `state.key.user_id`, supplied by aiogram's
USER_IN_CHAT context for the real update sender. Chat IDs and bot-authored reply
messages are Telegram delivery targets, not identities; continuations retain
the same FSM key without persisting or accepting an actor override in data.
"""

__all__ = ["PrinterFSMContext", "PrinterFSMContextMiddleware"]

from collections.abc import Awaitable, Callable
from typing import Any, Unpack, cast

from aiogram import BaseMiddleware
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey
from aiogram.types import TelegramObject

from src.printers_bot.fsm_data import FSMData


class PrinterFSMContext:
    def __init__(self, state: FSMContext) -> None:
        self._state = state

    @property
    def storage(self) -> BaseStorage:
        return self._state.storage

    @property
    def key(self) -> StorageKey:
        return self._state.key

    async def set_state(self, state: StateType = None) -> None:
        await self._state.set_state(state)

    async def get_state(self) -> str | None:
        return await self._state.get_state()

    async def set_data(self, data: FSMData) -> None:
        await self._state.set_data(dict(data))

    async def get_data(self) -> FSMData:
        return cast(FSMData, await self._state.get_data())

    async def update_data(self, data: FSMData | None = None, **kwargs: Unpack[FSMData]) -> FSMData:
        values = dict(data) if data is not None else None
        return cast(FSMData, await self._state.update_data(values, **kwargs))

    async def clear(self) -> None:
        await self._state.clear()


class PrinterFSMContextMiddleware(BaseMiddleware):
    """Replace aiogram's `state` with `PrinterFSMContext`; register as an outer middleware of event observers."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        state = data.get("state")
        if isinstance(state, FSMContext):
            data["state"] = PrinterFSMContext(state)
        return await handler(event, data)
