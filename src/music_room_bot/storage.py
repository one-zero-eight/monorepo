__all__ = ["create_storage"]

from aiogram.fsm.storage.base import DefaultKeyBuilder
from aiogram.fsm.storage.pymongo import PyMongoStorage
from pymongo import AsyncMongoClient

from src.music_room_bot.config import settings


def create_storage() -> PyMongoStorage:
    """Persist FSM state, dialog contexts, and stacks in MongoDB."""
    return PyMongoStorage(
        client=AsyncMongoClient(settings.mongo.uri.get_secret_value()),
        db_name=settings.fsm_database_name,
        collection_name=settings.fsm_collection_name,
        key_builder=DefaultKeyBuilder(with_destiny=True),
    )
