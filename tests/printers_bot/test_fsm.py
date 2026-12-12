import datetime as dtm
from uuid import uuid4

import pytest
from aiogram import Bot, Dispatcher, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import DefaultKeyBuilder, StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Chat, Message, Update, User
from pymongo import AsyncMongoClient

from src.printers_bot.fsm_context import PrinterFSMContext, PrinterFSMContextMiddleware
from src.printers_bot.fsm_data import FSMData
from src.printers_bot.storage import create_storage
from tests.conftest_runtime_settings import PRINTERS_BOT_TOKEN


@pytest.mark.asyncio
async def test_dispatcher_injects_typed_context_and_keeps_plain_storage():
    storage = MemoryStorage()
    dispatcher = Dispatcher(storage=storage)
    router = Router()
    router.message.outer_middleware(PrinterFSMContextMiddleware())
    received = []

    @router.message()
    async def handler(message: Message, state: PrinterFSMContext):
        assert isinstance(state, PrinterFSMContext)
        await state.set_state("PrintWork:configure")
        await state.set_data({"copies": "1", "crop": "false"})
        await state.update_data({"printer": "test-printer"}, job_settings_message_id=None)
        received.append(await state.get_data())

    dispatcher.include_router(router)
    async with Bot(PRINTERS_BOT_TOKEN) as bot:
        await dispatcher.feed_update(
            bot,
            Update(
                update_id=1,
                message=Message(
                    message_id=1,
                    date=dtm.datetime.now(dtm.UTC),
                    chat=Chat(id=1001, type="private"),
                    from_user=User(id=1001, is_bot=False, first_name="Test"),
                    text="test",
                ),
            ),
        )
        context = dispatcher.fsm.get_context(bot, chat_id=1001, user_id=1001)
        assert received == [
            {"copies": "1", "crop": "false", "printer": "test-printer", "job_settings_message_id": None}
        ]
        assert await context.get_state() == "PrintWork:configure"
        assert await context.get_data() == received[0]
    await storage.close()


@pytest.mark.asyncio
async def test_existing_format_mongo_sessions_survive_storage_recreation(monkeypatch: pytest.MonkeyPatch):
    from src.printers_bot.config import settings

    database_name = f"test-printers-fsm-{uuid4().hex}"
    monkeypatch.setattr(settings, "fsm_database_name", database_name)
    storage = create_storage()
    client = AsyncMongoClient(settings.mongo.uri.get_secret_value())
    keys = [StorageKey(bot_id=987654321, chat_id=1000 + i, user_id=1000 + i) for i in range(32)]
    state_names = ["PrintWork:settings_menu", "ScanWork:scanning"]
    data: FSMData = {
        "copies": "2",
        "page_ranges": "1-3",
        "number_up": "2",
        "crop": "false",
        "scan_sides": "true",
        "job_settings_message_id": None,
    }
    try:
        # Seed Motor-era documents directly, not through the new wrapper.
        collection = client[database_name][settings.fsm_collection_name]
        builder = DefaultKeyBuilder()
        await collection.insert_many(
            [{"_id": builder.build(key), "state": state_names[i % 2], "data": dict(data)} for i, key in enumerate(keys)]
        )
        for i, key in enumerate(keys):
            context = PrinterFSMContext(FSMContext(storage, key))
            assert await context.get_state() == state_names[i % 2]
            assert await context.get_data() == data
            await context.update_data(copies="3", scan_name="restored.pdf")
        await storage.close()
        storage = create_storage()
        for i, key in enumerate(keys):
            context = PrinterFSMContext(FSMContext(storage, key))
            assert await context.get_state() == state_names[i % 2]
            restored = await context.get_data()
            assert restored["copies"] == "3"
            assert restored["crop"] == "false"
            assert restored["scan_name"] == "restored.pdf"
            await context.clear()
        assert await collection.count_documents({}) == 0
    finally:
        await storage.close()
        await client.drop_database(database_name)
        await client.close()
