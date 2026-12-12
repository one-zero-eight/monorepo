import asyncio
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]

os.chdir(BASE_DIR)

from src.printers_bot.api_client import api_client  # noqa: E402
from src.printers_bot.app import bot, create_dispatcher  # noqa: E402


async def main() -> None:
    from src.accounts_runtime import accounts_lifespan
    from src.printers_bot.config import settings

    async with accounts_lifespan(None, "printers-bot", settings) as accounts:
        dispatcher = create_dispatcher()
        try:
            api_client.start(accounts)
            await dispatcher.start_polling(bot)
        finally:
            await dispatcher.storage.close()
            await api_client.aclose()
            await bot.session.close()


asyncio.run(main())
