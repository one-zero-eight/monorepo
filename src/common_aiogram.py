"""Shared helpers for Telegram bots built with aiogram."""

__all__ = [
    "CustomDispatcher",
    "LogAllEventsMiddleware",
    "accessible_message",
    "callback_message",
    "create_session",
    "event_user",
    "user_api_middleware",
]

import asyncio
import inspect
import logging
import os
import ssl
from collections.abc import Awaitable, Callable
from typing import Any

import certifi
from aiogram import BaseMiddleware, Bot, Dispatcher
from aiogram import __version__ as aiogram_version
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.dispatcher.event.bases import UNHANDLED
from aiogram.dispatcher.event.handler import HandlerObject
from aiogram.types import CallbackQuery, InaccessibleMessage, Message, TelegramObject, Update, User
from aiohttp import ClientSession
from aiohttp.hdrs import USER_AGENT
from aiohttp.http import SERVER_SOFTWARE
from yarl import URL

from src.logging_ import logger

_SUPPORTED_SCHEMES = {"http", "https"}

# Every processed update is already logged by the bots' middlewares.
logging.getLogger("aiogram.event").setLevel(logging.WARNING)


class AiohttpProxySession(AiohttpSession):
    """AiohttpSession that routes requests through an HTTP(S) proxy.

    Proxy credentials may be embedded in the URL
    (``https://user:password@proxy.example.com:8443``): aiohttp takes them from
    the URL and sends them as ``Proxy-Authorization`` to the proxy only.
    """

    def __init__(self, proxy: str, ca_file: str | None = None, **kwargs: Any) -> None:
        # Don't pass ``proxy`` to the parent: it would build an aiohttp_socks
        # connector, which rejects the https:// scheme.
        super().__init__(**kwargs)

        if ca_file:
            # aiohttp uses a single SSL context for both TLS hops: the tunnel to
            # the proxy and the connection to the target. A proxy with a private
            # CA must therefore be trusted by this very context.
            context = ssl.create_default_context(cafile=certifi.where())
            context.load_verify_locations(cafile=ca_file)
            self._connector_init["ssl"] = context

        self.proxy = proxy

    async def create_session(self) -> ClientSession:
        if self._should_reset_connector:
            await self.close()

        if self._session is None or self._session.closed:
            self._session = ClientSession(
                connector=self._connector_type(**self._connector_init),
                headers={USER_AGENT: f"{SERVER_SOFTWARE} aiogram/{aiogram_version}"},
                proxy=self._proxy_url,
            )
            self._should_reset_connector = False

        return self._session

    @property
    def proxy(self) -> str:
        return self._proxy_url

    @proxy.setter
    def proxy(self, proxy: Any) -> None:
        scheme = URL(proxy).scheme
        if scheme not in _SUPPORTED_SCHEMES:
            raise ValueError(f"{type(self).__name__} supports only http(s) proxies, got {scheme!r}")

        # Keep the parent's attribute in sync as well: it is what the parent
        # class uses internally (its getter/setter build a socks connector).
        self._proxy = str(proxy)
        self._proxy_url = str(proxy)
        self._should_reset_connector = True


def create_session(proxy_url: str | None = None, ca_file: str | None = None) -> AiohttpSession | None:
    """Create a session for the given proxy URL (or ``None`` without a proxy)."""
    if not proxy_url:
        return None

    url = URL(proxy_url)
    if url.scheme in _SUPPORTED_SCHEMES:
        return AiohttpProxySession(proxy_url, ca_file=ca_file)

    return AiohttpSession(proxy=str(url))


def callback_message(callback: CallbackQuery) -> Message | InaccessibleMessage:
    """Message with the pressed inline button; it exists for keyboards that the bots send themselves."""
    if callback.message is None:
        raise ValueError("Callback query has no message")
    return callback.message


def accessible_message(callback: CallbackQuery) -> Message:
    """Message with the pressed inline button, which must still be accessible to edit it."""
    message = callback_message(callback)
    if not isinstance(message, Message):
        raise TypeError("Callback message is no longer accessible")
    return message


def event_user(event: Message | CallbackQuery) -> User:
    """Sender of a private chat message or callback query."""
    if event.from_user is None:
        raise ValueError("Event has no sender")
    return event.from_user


def _describe_event(event: TelegramObject, user: User | None) -> str:
    if user is None:
        user_string = "User <unknown>"
    elif user.username:
        user_string = f"User @{user.username}<{user.id}>"
    else:
        user_string = f"User <{user.id}>"
    event_type = type(event).__name__
    if isinstance(event, Message):
        if event.text is None:
            return f"{user_string}: [{event_type}] `no-text`"
        message_text = f"{event.text[:50]}..." if len(event.text) > 50 else event.text
        return f"{user_string}: [{event_type}] `{message_text}`"
    if isinstance(event, CallbackQuery):
        return f"{user_string}: [{event_type}] `{event.data}`"
    return f"{user_string}: [{event_type}]"


async def user_api_middleware(
    handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
    event: TelegramObject,
    data: dict[str, Any],
) -> Any:
    """Bind the API before filters run, using the sender of this update, not the message being replied to."""
    user: User | None = data.get("event_from_user")
    if user is not None:
        data["api"] = data.pop("api_client").for_user(user.id)
    return await handler(event, data)


class LogAllEventsMiddleware(BaseMiddleware):
    """Log every handled message and callback query with the handler duration and a link to its source."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        loop = asyncio.get_running_loop()
        start_time = loop.time()
        result = await handler(event, data)
        duration = loop.time() - start_time
        # get to `aiogram.dispatcher.event.TelegramEventObserver.trigger` method
        frame = inspect.currentframe()
        try:
            while frame is not None:
                if frame.f_code.co_name == "trigger":
                    handler_object = frame.f_locals.get("handler")
                    if isinstance(handler_object, HandlerObject):
                        logger.handle(self._create_log_record(handler_object, event, duration))
                    break
                frame = frame.f_back
        finally:
            del frame
        return result

    def _create_log_record(self, handler: HandlerObject, event: TelegramObject, duration: float) -> logging.LogRecord:
        callback = handler.callback
        func_name = getattr(callback, "__name__", repr(callback))
        user = event.from_user if isinstance(event, Message | CallbackQuery) else None
        record = logging.LogRecord(
            name="src.common_aiogram.LogAllEventsMiddleware",
            level=logging.INFO,
            pathname=inspect.getsourcefile(callback) or "",
            lineno=inspect.getsourcelines(callback)[1],
            msg=f"Handler `{func_name}` took {int(duration * 1000)} ms: {_describe_event(event, user)}",
            args=(),
            exc_info=None,
            func=func_name,
        )
        record.relativePath = os.path.relpath(record.pathname)
        return record


class CustomDispatcher(Dispatcher):
    """Dispatcher that answers updates no handler has processed."""

    async def _send_dunno_message(self, bot: Bot, chat_id: int) -> None:
        await bot.send_message(chat_id, "⚡️ I don't understand you. Please, use /start command.")

    async def _listen_update(self, update: Update, **kwargs: Any) -> Any:
        res = await super()._listen_update(update, **kwargs)
        if res is UNHANDLED:
            bot: Bot | None = kwargs.get("bot")
            event_from_user: User | None = kwargs.get("event_from_user")
            logger.warning(f"Unknown event from user. {_describe_event(update.event, event_from_user)}")
            if bot is not None and event_from_user is not None:
                await self._send_dunno_message(bot, event_from_user.id)
        return res
