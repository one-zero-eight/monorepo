from collections.abc import Awaitable, Callable
from collections.abc import Set as AbstractSet
from typing import Any

from aiogram import BaseMiddleware, Router
from aiogram.types import CallbackQuery, Message, TelegramObject
from aiogram_dialog import DialogManager
from fluent.runtime import FluentLocalization

from src.music_room_bot.api_client import MusicRoomUserApi
from src.music_room_bot.constants import DIALOG_I18N_FORMAT_KEY


def dialog_api(manager: DialogManager) -> MusicRoomUserApi:
    """Widget callbacks receive the dialog manager, not aiogram's injected arguments."""
    return manager.middleware_data["api"]


# That middleware used specifically for aiogram_dialog,
# since it does not support usual aiogram i18n
class DialogI18nMiddleware(BaseMiddleware):
    def __init__(
        self,
        l10ns: dict[str, FluentLocalization],
        default_lang: str,
    ):
        super().__init__()
        self.l10ns = l10ns
        self.default_lang = default_lang

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        lang = self.default_lang
        if isinstance(event, Message | CallbackQuery) and event.from_user and event.from_user.language_code:
            lang = event.from_user.language_code

        l10n = self.l10ns.get(lang, self.l10ns[self.default_lang])
        data[DIALOG_I18N_FORMAT_KEY] = l10n.format_value

        return await handler(event, data)

    def setup(
        self: BaseMiddleware,
        router: Router,
        exclude: AbstractSet[str] | None = None,
    ) -> BaseMiddleware:
        """
        Register middleware for all events in the Router
        """
        if exclude is None:
            exclude = set()
        exclude_events = {"update", *exclude}
        for event_name, observer in router.observers.items():
            if event_name in exclude_events:
                continue
            observer.outer_middleware(self)
        return self
