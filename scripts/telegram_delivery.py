"""Shared safeguards for one-off Telegram deliveries."""

import argparse
import asyncio
import math
from collections.abc import Awaitable, Callable

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from pydantic import SecretStr

from src.common_aiogram import create_session


def positive_number(value: str) -> float:
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("Expected a positive number")
    return number


def delivery_parser(description: str | None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=description)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true", help="Send messages and apply changes")
    mode.add_argument("--dry-run", action="store_true", help="Preview only (default)")
    parser.add_argument("--delay", type=positive_number, default=0.1, help="Seconds between deliveries")
    return parser


def create_bot(token: SecretStr, proxy: SecretStr | None) -> Bot:
    value = token.get_secret_value()
    if value.endswith(":change-me"):
        raise SystemExit("Configure the bot token before sending messages")
    return Bot(value, session=create_session(proxy.get_secret_value() if proxy else None))


async def deliver(send: Callable[[], Awaitable[object]], recipient: int | str) -> bool:
    try:
        try:
            await send()
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after)
            await send()
    except TelegramAPIError as exc:
        print(f"Failed: {recipient} ({type(exc).__name__})")
        return False
    return True
