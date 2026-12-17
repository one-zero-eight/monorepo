from pathlib import Path
from typing import Any, Protocol

from aiogram_dialog.api.protocols import DialogManager
from aiogram_dialog.widgets.common import WhenCondition
from aiogram_dialog.widgets.text import Text
from fluent.runtime import FluentLocalization, FluentResourceLoader

from src.music_room_bot.constants import DIALOG_I18N_FORMAT_KEY
from src.music_room_bot.middlewares import DialogI18nMiddleware

LOCALES_DIR = Path(__file__).resolve().parent / "locales"


class Values(Protocol):
    def __getitem__(self, item: Any) -> Any:
        raise NotImplementedError


class I18NFormat(Text):
    def __init__(self, text: str, when: WhenCondition = None):
        super().__init__(when)
        self.text = text

    async def _render_text(self, data: dict, manager: DialogManager) -> str:
        format_text = manager.middleware_data.get(
            DIALOG_I18N_FORMAT_KEY,
            default_format_text,
        )
        translated_text = format_text(self.text, data)
        return translated_text.format(**data)


def default_format_text(text: str, data: Values) -> str:
    return text.format_map(data)


def make_i18n_middleware(locales: list[str], default_locale: str = "en"):
    loader = FluentResourceLoader(str(LOCALES_DIR / "{locale}" / "LC_MESSAGES"))
    l10ns = {
        locale: FluentLocalization(
            [locale, default_locale],
            ["dialog.ftl"],
            loader,
        )
        for locale in locales
    }
    return DialogI18nMiddleware(l10ns, default_locale)
