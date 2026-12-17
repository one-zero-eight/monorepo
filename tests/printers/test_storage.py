import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError

from src.printers.mongo import User, UserRole
from src.printers.temp_files import TempDirectory


def test_beanie_reads_existing_user_collection_without_rewriting(printers_client: TestClient):
    async def scenario() -> None:
        collection = User.get_pymongo_collection()
        originals = [
            {
                "_id": ObjectId(),
                "innohassle_id": f"legacy-printers-{i}",
                "role": "admin" if i % 2 else "default",
                "unrelated_field": {"keep": i},
            }
            for i in range(128)
        ]
        try:
            await collection.insert_many(originals)
            for i, original in enumerate(originals):
                user = await User.find_one(User.innohassle_id == original["innohassle_id"])
                assert user is not None
                assert user.id == original["_id"]
                assert user.role == (UserRole.ADMIN if i % 2 else UserRole.DEFAULT)
                assert await collection.find_one({"_id": original["_id"]}) == original
            with pytest.raises(DuplicateKeyError):
                await User(innohassle_id="legacy-printers-0").insert()
        finally:
            await collection.delete_many({"_id": {"$in": [item["_id"] for item in originals]}})

    assert printers_client.portal is not None
    printers_client.portal.call(scenario)


def test_process_temp_directories_never_delete_other_jobs(tmp_path):
    first, second = TempDirectory(), TempDirectory()
    first.setup(tmp_path)
    active = first.path / "active.pdf"
    active.write_bytes(b"active job")
    try:
        second.setup(tmp_path)
        assert second.path != first.path
        assert active.read_bytes() == b"active job"
        second.cleanup()
        assert active.read_bytes() == b"active job"
    finally:
        first.cleanup()
    assert list(tmp_path.iterdir()) == []
