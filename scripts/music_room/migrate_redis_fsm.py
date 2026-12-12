# /// script
# requires-python = ">=3.14"
# dependencies = [
#     "colorlog>=6.12.0",
#     "fastapi>=0.141.1",
#     "pydantic>=2.13.5",
#     "pymongo>=4.17.0",
#     "pyyaml>=6.0.3",
#     "redis>=8.2.0",
# ]
# ///

"""Copy stopped Music Room bot FSM sessions from Redis to MongoDB; dry-run unless --apply is given."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any, NoReturn

from bson import BSON
from pymongo import AsyncMongoClient
from redis.asyncio import Redis

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPOSITORY_ROOT))


def reject_nonfinite_number(value: str) -> NoReturn:
    raise ValueError(f"FSM data contains a non-finite JSON number: {value}")


async def read_redis_documents(source: Redis, key_pattern: str) -> dict[str, dict[str, Any]]:
    documents: dict[str, dict[str, Any]] = {}
    async for key in source.scan_iter(match=key_pattern):
        document_id, _, field = key.rpartition(":")
        if field == "lock":
            continue
        if field not in {"state", "data"}:
            raise ValueError(f"Unexpected Redis FSM key: {key}")
        value = await source.get(key)
        ttl = await source.pttl(key)
        if value is None or ttl == -2:
            continue
        if ttl != -1:
            raise ValueError(f"Expiring Redis key cannot be imported without changing its lifetime: {key}")
        if field == "data":
            value = json.loads(value, parse_constant=reject_nonfinite_number)
            if not isinstance(value, dict):
                raise ValueError(f"FSM data must be a JSON object: {key}")
        # Redis keeps state and JSON data in separate keys; PyMongoStorage keeps both under the base key.
        documents.setdefault(document_id, {"_id": document_id})[field] = value
    for document in documents.values():
        if len(BSON.encode(document)) > 16 * 1024 * 1024:
            raise ValueError(f"FSM document exceeds the MongoDB size limit: {document['_id']}")
    return documents


async def migrate(redis_url: str, key_pattern: str, *, apply: bool) -> None:
    from src.music_room_bot.config import settings

    async with (
        Redis.from_url(redis_url, decode_responses=True) as source,
        AsyncMongoClient(settings.mongo.uri.get_secret_value()) as client,
    ):
        documents = await read_redis_documents(source, key_pattern)
        if not documents:
            raise ValueError("No FSM records matched. Check the Redis URL, database, and key pattern.")
        collection = client[settings.fsm_database_name][settings.fsm_collection_name]
        missing = []
        # Validate all source records and destination conflicts before writing anything.
        for document in documents.values():
            existing = await collection.find_one({"_id": document["_id"]})
            if existing is None:
                missing.append(document)
            elif existing != document:
                raise ValueError(f"Destination FSM record differs; refusing to overwrite: {document['_id']}")
        print(
            f"{len(documents)} FSM documents: {len(missing)} new, {len(documents) - len(missing)} already matching; "
            f"target {settings.fsm_database_name}.{settings.fsm_collection_name}"
        )
        if not apply:
            print("Dry run: no data changed. Stop both bot versions and rerun with --apply to import.")
            return
        if await read_redis_documents(source, key_pattern) != documents:
            raise RuntimeError("Redis changed during preflight. Stop its writers before importing.")
        for document in missing:
            # Insert only: never replace sessions or other documents already present in the destination.
            await collection.insert_one(document)
        for document in documents.values():
            if await collection.find_one({"_id": document["_id"]}) != document:
                raise RuntimeError(f"Imported FSM record failed verification: {document['_id']}")
        if await read_redis_documents(source, key_pattern) != documents:
            raise RuntimeError("Redis changed during import. Leave both bot versions stopped and review the snapshot.")
        print("Import verified. Redis was not modified; keep its backup until the MongoDB bot is verified.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--redis-url", default=os.environ.get("MUSIC_ROOM_REDIS_URL"))
    parser.add_argument("--key-pattern", default="fsm:*", help="Source FSM keys; use a bot-specific Redis database")
    parser.add_argument("--apply", action="store_true", help="Insert missing sessions after a successful preflight")
    args = parser.parse_args()
    if not args.redis_url:
        parser.error("Set MUSIC_ROOM_REDIS_URL or pass --redis-url")
    asyncio.run(migrate(args.redis_url, args.key_pattern, apply=args.apply))


if __name__ == "__main__":
    main()
