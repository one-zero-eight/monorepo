import asyncio
import datetime as dtm

from aiogram import Bot, F, types
from aiogram.filters import ExceptionTypeFilter
from aiogram.types import BufferedInputFile, ErrorEvent
from aiogram.utils.i18n import I18n
from aiogram.utils.i18n.middleware import SimpleI18nMiddleware
from aiogram_dialog import setup_dialogs
from aiogram_dialog.api.exceptions import UnknownIntent

from src.common_aiogram import CustomDispatcher, LogAllEventsMiddleware, create_session
from src.logging_ import logger
from src.music_room_bot.api_client import MusicRoomApi
from src.music_room_bot.constants import bot_commands, bot_description, bot_name, bot_short_description
from src.music_room_bot.i18n import LOCALES_DIR, make_i18n_middleware
from src.music_room_bot.storage import create_storage

from .config import settings

RETRY_DELAY_SECONDS = 5

if settings.proxy_url:
    logger.info("Using proxy")
session = create_session(settings.proxy_url.get_secret_value() if settings.proxy_url else None)
bot = Bot(token=settings.bot_token.get_secret_value(), session=session)


dp = CustomDispatcher(storage=create_storage())
log_all_events_middleware = LogAllEventsMiddleware()
dp.message.middleware(log_all_events_middleware)
dp.callback_query.middleware(log_all_events_middleware)


@dp.error(ExceptionTypeFilter(UnknownIntent), F.update.callback_query.as_("callback_query"))
async def unknown_intent_handler(event: ErrorEvent, callback_query: types.CallbackQuery):
    await callback_query.answer("Unknown intent: Please, try to restart the action.")


from src.music_room_bot.routers.admin import router as router_admin  # noqa: E402
from src.music_room_bot.routers.booking import router as router_bookings  # noqa: E402
from src.music_room_bot.routers.poll import router as router_poll  # noqa: E402
from src.music_room_bot.routers.registration import router as router_registration  # noqa: E402
from src.music_room_bot.routers.schedule import router as router_image_schedule  # noqa: E402
from src.music_room_bot.routers.start_help_menu import router as start_help_menu_router  # noqa: E402

dp.include_router(router_registration)  # sink for not registered users
dp.include_router(start_help_menu_router)  # start, help, menu commands
dp.include_router(router_admin)  # admin commands
dp.include_router(router_bookings)  # everything about bookings (create, show, etc.)
dp.include_router(router_image_schedule)  # schedule commands (show image)
dp.include_router(router_poll)  # still-using-music-room poll

setup_dialogs(dp)

i18n = I18n(path=LOCALES_DIR, default_locale="en", domain="messages")
dialog_i18n_middleware = make_i18n_middleware(locales=["ru", "en"], default_locale="en")
i18n_middleware = SimpleI18nMiddleware(i18n)
i18n_middleware.setup(dp)
dialog_i18n_middleware.setup(dp)


async def fetch_users_list(api_client: MusicRoomApi) -> BufferedInputFile:
    response = await api_client.export_users_for_receptionists()
    if not response:
        raise RuntimeError("Couldn't fetch the list of users from API")
    bytes_, filename = response
    return BufferedInputFile(bytes_, filename)


async def get_users_list_from_api(api_client: MusicRoomApi) -> BufferedInputFile:
    """Fetch the docx list of users, retrying twice."""
    for attempt in range(1, 3):
        try:
            return await fetch_users_list(api_client=api_client)
        except Exception:  # noqa: BLE001 # retried, the last attempt raises
            logger.warning(f"Couldn't fetch the list of users from API (attempt {attempt}/3)", exc_info=True)
            await asyncio.sleep(RETRY_DELAY_SECONDS)
    return await fetch_users_list(api_client=api_client)


async def send_users_list_document(telegram_id: int, document: BufferedInputFile) -> None:
    try:
        await bot.send_document(telegram_id, document, caption="Here is the list of users.")
        logger.info(f"Successfully sent the list of users to {telegram_id}")
    except Exception as e:  # noqa: BLE001 # one unavailable receptionist must not stop the others
        logger.warning("Couldn't send the list of users to %s. Please check: %s", telegram_id, e)


async def run_receptionist_scheduler(api_client: MusicRoomApi) -> None:
    # Fetch the list of users from API
    document = await get_users_list_from_api(api_client=api_client)
    # Send document to receptionists
    for telegram_id in settings.users:
        await send_users_list_document(telegram_id, document)


async def receptionist_scheduler_loop(notification_time: dtm.time, api_client: MusicRoomApi) -> None:
    while True:
        # Calculate the time until the next notification
        current_date = dtm.datetime.now(dtm.UTC)
        planned_date = dtm.datetime(
            current_date.year,
            current_date.month,
            current_date.day,
            notification_time.hour,
            notification_time.minute,
            tzinfo=dtm.UTC,
        )
        days_until_monday = (7 - current_date.weekday()) % 7
        planned_date += dtm.timedelta(days=days_until_monday)
        if planned_date < current_date:
            planned_date += dtm.timedelta(days=7)
        wait = (planned_date - current_date).total_seconds()

        # Sleep until the next notification
        logger.info(f"Waiting {wait} seconds until next notification")
        await asyncio.sleep(wait)
        logger.info("Sending the list of users")
        try:
            await run_receptionist_scheduler(api_client=api_client)
        except Exception:  # noqa: BLE001 # the next weekly notification is still scheduled
            logger.error("Receptionist notification failed", exc_info=True)


async def configure_bot() -> None:
    # Set bot name, description and commands
    existing_bot = {
        "name": (await bot.get_my_name()).name,
        "description": (await bot.get_my_description()).description,
        "shortDescription": (await bot.get_my_short_description()).short_description,
        "commands": await bot.get_my_commands(),
    }
    if existing_bot["name"] != bot_name:
        await bot.set_my_name(bot_name)
    if existing_bot["description"] != bot_description:
        await bot.set_my_description(bot_description)
    if existing_bot["shortDescription"] != bot_short_description:
        await bot.set_my_short_description(bot_short_description)
    if existing_bot["commands"] != bot_commands:
        await bot.set_my_commands(bot_commands)


async def run_polling(api_client: MusicRoomApi) -> None:
    await configure_bot()
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(
        bot, api_client=api_client, allowed_updates=dp.resolve_used_update_types(), handle_signals=False
    )


async def run_receptionist_notifications(api_client: MusicRoomApi) -> None:
    if not (settings.users and settings.notification_time):
        logger.info("Receptionist notifications disabled (need users and notification_time)")
        return
    await receptionist_scheduler_loop(settings.notification_time, api_client=api_client)
