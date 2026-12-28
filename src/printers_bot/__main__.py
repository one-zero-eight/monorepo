import asyncio
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]

os.chdir(BASE_DIR)

from src.accounts_runtime import accounts_client  # noqa: E402
from src.auth.service_to_service import service_http  # noqa: E402
from src.logging_ import logger  # noqa: E402
from src.printers_bot.api_client import PrintersApi  # noqa: E402
from src.printers_bot.app import bot, create_dispatcher  # noqa: E402


async def main() -> None:
    from src.printers_bot.config import root_settings, settings

    async with (
        accounts_client(
            service_name="printers-bot",
            environment=root_settings.environment,
            api_url=settings.accounts.api_url,
            api_key=settings.accounts.api_key,
            local_signing_key=root_settings.local_signing_key,
            logger=logger,
        ) as accounts,
        service_http(accounts, settings.printers_integration, audience="printers") as http,
    ):
        api_client = PrintersApi(http, str(http.base_url))
        dispatcher = create_dispatcher()
        try:
            await dispatcher.start_polling(bot, api_client=api_client)
        finally:
            await dispatcher.storage.close()
            await bot.session.close()


asyncio.run(main())
