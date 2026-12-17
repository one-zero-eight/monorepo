__all__ = ["create_storage"]

from aiogram.fsm.storage.pymongo import PyMongoStorage
from pymongo import AsyncMongoClient

from src.printers_bot.config import settings


def create_storage() -> PyMongoStorage:
    """FSM storage with the database, collection and key builder of the standalone bot."""
    return PyMongoStorage(
        client=AsyncMongoClient(settings.mongo.uri.get_secret_value()),
        db_name=settings.fsm_database_name,
        collection_name=settings.fsm_collection_name,
    )
