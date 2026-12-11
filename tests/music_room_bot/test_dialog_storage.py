from uuid import uuid4

import pytest
from aiogram import Bot
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import DisabledEventIsolation
from aiogram_dialog.api.entities import Context, Stack
from aiogram_dialog.context.storage import StorageProxy
from pymongo import AsyncMongoClient

from src.music_room_bot.routers.booking.states import CreateBookingStates
from src.music_room_bot.storage import create_storage
from tests.conftest_runtime_settings import MUSIC_ROOM_BOT_TOKEN


@pytest.mark.asyncio
@pytest.mark.parametrize("session_count", [1, 32])
async def test_booking_dialogs_and_fsm_survive_mongodb_storage_restart(
    monkeypatch: pytest.MonkeyPatch, session_count: int
):
    from src.music_room_bot.config import settings

    database_name = f"test-music-room-fsm-{uuid4().hex}"
    monkeypatch.setattr(settings, "fsm_database_name", database_name)
    storage = create_storage()
    client = AsyncMongoClient(settings.mongo.uri.get_secret_value())
    collection = client[database_name][settings.fsm_collection_name]
    async with Bot(MUSIC_ROOM_BOT_TOKEN) as bot:

        def proxy(chat_id: int) -> StorageProxy:
            return StorageProxy(
                storage=storage,
                events_isolation=DisabledEventIsolation(),
                user_id=chat_id,
                chat_id=chat_id,
                thread_id=None,
                business_connection_id=None,
                bot=bot,
                state_groups={"CreateBookingStates": CreateBookingStates},
            )

        try:
            for chat_id in range(1001, 1001 + session_count):
                fsm = FSMContext(storage, StorageKey(bot_id=bot.id, chat_id=chat_id, user_id=chat_id))
                await fsm.set_state(CreateBookingStates.choose_time)
                await fsm.set_data({"telegram_id": chat_id, "registered": True})
                original = proxy(chat_id)
                context = Context(
                    _intent_id="booking-test",
                    _stack_id="",
                    state=CreateBookingStates.choose_time,
                    start_data={"telegram_id": chat_id},
                    dialog_data={"selected_date": "2030-01-07", "telegram_id": chat_id},
                    widget_data={"chosen": "11:00"},
                )
                await original.save_context(context)
                await original.save_stack(Stack(_id="", intents=[context.id], last_message_id=42))
                await original.unlock()
            await storage.close()
            storage = create_storage()
            assert await collection.count_documents({}) == session_count * 3
            for chat_id in range(1001, 1001 + session_count):
                fsm = FSMContext(storage, StorageKey(bot_id=bot.id, chat_id=chat_id, user_id=chat_id))
                assert await fsm.get_state() == CreateBookingStates.choose_time.state
                assert await fsm.get_data() == {"telegram_id": chat_id, "registered": True}
                restarted = proxy(chat_id)
                restored = await restarted.load_context("booking-test")
                assert restored.state is CreateBookingStates.choose_time
                assert restored.start_data == {"telegram_id": chat_id}
                assert restored.dialog_data == {"selected_date": "2030-01-07", "telegram_id": chat_id}
                assert restored.widget_data == {"chosen": "11:00"}
                stack = await restarted.load_stack()
                assert stack.intents == [restored.id]
                assert stack.last_message_id == 42
                await fsm.clear()
                # Clearing the default FSM must not clear its separate dialog context or stack.
                assert (await restarted.load_context("booking-test")).dialog_data == restored.dialog_data
                await restarted.remove_context("booking-test")
                await restarted.remove_stack("")
                await restarted.unlock()
            assert await collection.count_documents({}) == 0
        finally:
            await storage.close()
            await client.drop_database(database_name)
            assert database_name not in await client.list_database_names()
            await client.close()
