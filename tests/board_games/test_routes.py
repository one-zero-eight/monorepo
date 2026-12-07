import datetime as dtm
from io import BytesIO
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from src.board_games.config import settings


def make_admin(board_games_client: TestClient, superadmin_headers: dict[str, str]) -> None:
    response = board_games_client.post(
        "/users/change_role",
        params={"role": "admin", "user_to_change_email": "test-user-1@innopolis.university"},
        headers=superadmin_headers,
    )
    assert response.status_code == 200


def test_admin_can_upload_board_game_photo(
    board_games_client: TestClient,
    superadmin_headers: dict[str, str],
    user_headers: dict[str, str],
):
    make_admin(board_games_client, superadmin_headers)
    created = board_games_client.post(
        "/admin/board-games",
        json={"title": "Photo Game", "total_copies": 1},
        headers=user_headers,
    )
    game_id = created.json()["id"]

    image = Image.new("RGB", (800, 600), "blue")
    image_buffer = BytesIO()
    image.save(image_buffer, format="PNG")
    uploaded = board_games_client.post(
        f"/admin/board-games/{game_id}/photo",
        files={"photo_file": ("photo.png", image_buffer.getvalue(), "image/png")},
        headers=user_headers,
    )

    assert uploaded.status_code == 200
    assert uploaded.json()["has_photo"] is True
    assert "photo_file_id" not in uploaded.json()

    photo = board_games_client.get(f"/board-games/{game_id}/photo", follow_redirects=False)
    assert photo.status_code == 307
    photo_url = urlsplit(photo.headers["location"])
    assert photo_url.scheme == ("https" if settings.minio.secure else "http")
    assert photo_url.netloc == settings.minio.endpoint
    assert photo_url.path.startswith(f"/{board_games_client.app.state.minio_store.bucket_name}/")
    assert photo_url.path.count("/") == 2
    assert photo_url.path.endswith("-512")


@pytest.mark.parametrize("extra_bytes", [0, 1])
def test_admin_photo_upload_enforces_byte_limit(
    board_games_client: TestClient,
    superadmin_headers: dict[str, str],
    user_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    extra_bytes: int,
):
    make_admin(board_games_client, superadmin_headers)
    created = board_games_client.post(
        "/admin/board-games",
        json={"title": "Oversized Photo"},
        headers=user_headers,
    )
    assert created.status_code == 200

    image_buffer = BytesIO()
    Image.new("RGB", (16, 16), "blue").save(image_buffer, format="PNG")
    image_bytes = image_buffer.getvalue()
    monkeypatch.setattr(settings, "max_photo_size_bytes", len(image_bytes))
    response = board_games_client.post(
        f"/admin/board-games/{created.json()['id']}/photo",
        files={"photo_file": ("photo.png", image_bytes + b"x" * extra_bytes, "image/png")},
        headers=user_headers,
    )

    if extra_bytes == 0:
        assert response.status_code == 200
        assert response.json()["has_photo"] is True
        return

    assert response.status_code == 413
    assert response.json()["detail"] == f"Photo is too large; maximum size is {len(image_bytes)} bytes"
    minio_store = board_games_client.app.state.minio_store
    assert list(minio_store.client.list_objects(minio_store.bucket_name)) == []


@pytest.mark.parametrize("dimensions, max_pixels", [((20, 20), 100), ((16384, 1), 20_000_000)])
def test_admin_photo_upload_rejects_large_dimensions(
    board_games_client: TestClient,
    superadmin_headers: dict[str, str],
    user_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    dimensions: tuple[int, int],
    max_pixels: int,
):
    make_admin(board_games_client, superadmin_headers)
    created = board_games_client.post(
        "/admin/board-games",
        json={"title": "Large Dimensions"},
        headers=user_headers,
    )
    assert created.status_code == 200

    monkeypatch.setattr(settings, "max_photo_pixels", max_pixels)
    image_buffer = BytesIO()
    Image.new("RGB", dimensions, "blue").save(image_buffer, format="PNG")
    response = board_games_client.post(
        f"/admin/board-games/{created.json()['id']}/photo",
        files={"photo_file": ("photo.png", image_buffer.getvalue(), "image/png")},
        headers=user_headers,
    )

    assert response.status_code == 413
    assert response.json()["detail"] == "Image dimensions are too large"
    minio_store = board_games_client.app.state.minio_store
    assert list(minio_store.client.list_objects(minio_store.bucket_name)) == []


def test_failed_photo_replacement_removes_partial_upload(
    board_games_client: TestClient,
    superadmin_headers: dict[str, str],
    user_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
):
    make_admin(board_games_client, superadmin_headers)
    created = board_games_client.post(
        "/admin/board-games",
        json={"title": "Photo Replacement"},
        headers=user_headers,
    )
    assert created.status_code == 200
    game_id = created.json()["id"]

    image_buffer = BytesIO()
    Image.new("RGB", (800, 600), "blue").save(image_buffer, format="PNG")
    files = {"photo_file": ("photo.png", image_buffer.getvalue(), "image/png")}
    uploaded = board_games_client.post(f"/admin/board-games/{game_id}/photo", files=files, headers=user_headers)
    assert uploaded.status_code == 200
    old_photo = board_games_client.get(f"/board-games/{game_id}/photo", follow_redirects=False)
    assert old_photo.status_code == 307

    minio_store = board_games_client.app.state.minio_store
    old_objects = {obj.object_name for obj in minio_store.client.list_objects(minio_store.bucket_name)}
    assert len(old_objects) == 2
    put_object = minio_store.client.put_object

    def fail_thumbnail_upload(**kwargs):
        if kwargs["object_name"].endswith("-512"):
            raise OSError("Thumbnail upload failed")
        return put_object(**kwargs)

    monkeypatch.setattr(minio_store.client, "put_object", fail_thumbnail_upload)
    replacement = board_games_client.post(f"/admin/board-games/{game_id}/photo", files=files, headers=user_headers)

    assert replacement.status_code == 500
    assert replacement.json()["detail"] == "Failed to store image"
    assert {obj.object_name for obj in minio_store.client.list_objects(minio_store.bucket_name)} == old_objects
    photo = board_games_client.get(f"/board-games/{game_id}/photo", follow_redirects=False)
    assert photo.status_code == 307
    assert photo.headers["location"] == old_photo.headers["location"]


def test_photo_file_id_can_only_be_set_through_upload(
    board_games_client: TestClient,
    superadmin_headers: dict[str, str],
    user_headers: dict[str, str],
):
    make_admin(board_games_client, superadmin_headers)
    created_with_photo_id = board_games_client.post(
        "/admin/board-games",
        json={"title": "Injected Photo", "photo_file_id": "external-id"},
        headers=user_headers,
    )
    assert created_with_photo_id.status_code == 422

    created = board_games_client.post(
        "/admin/board-games",
        json={"title": "Protected Photo"},
        headers=user_headers,
    )
    patched = board_games_client.patch(
        f"/admin/board-games/{created.json()['id']}",
        json={"photo_file_id": "external-id"},
        headers=user_headers,
    )
    assert patched.status_code == 422


def test_user_can_see_available_games_and_reserve(
    board_games_client: TestClient,
    superadmin_headers: dict[str, str],
    user_headers: dict[str, str],
):
    make_admin(board_games_client, superadmin_headers)
    created = board_games_client.post(
        "/admin/board-games",
        json={
            "title": "Catan",
            "description": "Trade and build",
            "total_copies": 1,
        },
        headers=user_headers,
    )
    assert created.status_code == 200
    assert created.json()["has_photo"] is False
    assert "photo_file_id" not in created.json()
    game_id = created.json()["id"]

    listed = board_games_client.get("/board-games", headers=user_headers)
    assert listed.status_code == 200
    assert listed.json()[0]["available_copies"] == 1

    listed_admin = board_games_client.get("/admin/board-games", headers=user_headers)
    assert listed_admin.status_code == 200
    assert listed_admin.json()[0]["available_in_storage"] == 1

    today = dtm.datetime.now(dtm.UTC).date()
    return_date = (today + dtm.timedelta(days=1)).isoformat()
    updated_return_date = (today + dtm.timedelta(days=7)).isoformat()

    missing_telegram = board_games_client.post(
        f"/board-games/{game_id}/reservations",
        json={"return_date": return_date},
        headers=user_headers,
    )
    assert missing_telegram.status_code == 422

    missing_return_date = board_games_client.post(
        f"/board-games/{game_id}/reservations",
        json={"tg_alias": "@test_user_one"},
        headers=user_headers,
    )
    assert missing_return_date.status_code == 422

    reserved = board_games_client.post(
        f"/board-games/{game_id}/reservations",
        json={
            "tg_alias": "@test_user_one",
            "return_date": return_date,
            "when_available": "tomorrow evening",
            "comments": "Please keep the box complete",
        },
        headers=user_headers,
    )
    assert reserved.status_code == 200
    assert reserved.json()["status"] == "reserved"
    assert reserved.json()["tg_alias"] == "@test_user_one"
    assert reserved.json()["return_date"] == return_date
    assert reserved.json()["when_available"] == "tomorrow evening"
    assert reserved.json()["comments"] == "Please keep the box complete"
    reservation_id = reserved.json()["id"]

    edited = board_games_client.patch(
        f"/users/me/reservations/{reservation_id}",
        json={
            "tg_alias": "@changed_user",
            "return_date": updated_return_date,
            "when_available": "next week",
            "comments": "Updated note",
        },
        headers=user_headers,
    )
    assert edited.status_code == 200
    assert edited.json()["tg_alias"] == "@changed_user"
    assert edited.json()["return_date"] == updated_return_date
    assert edited.json()["when_available"] == "next week"
    assert edited.json()["comments"] == "Updated note"

    unavailable = board_games_client.post(
        f"/board-games/{game_id}/reservations",
        json={"tg_alias": "@test_user_one", "return_date": return_date},
        headers=user_headers,
    )
    assert unavailable.status_code == 409
    assert unavailable.json()["detail"] == "You already have an active reservation for this board game"

    listed_admin_after_reservation = board_games_client.get("/admin/board-games", headers=user_headers)
    assert listed_admin_after_reservation.status_code == 200
    assert listed_admin_after_reservation.json()[0]["available_in_storage"] == 1


def test_taken_reservation_blocks_another_copy_until_returned(
    board_games_client: TestClient,
    superadmin_headers: dict[str, str],
    user_headers: dict[str, str],
):
    make_admin(board_games_client, superadmin_headers)
    created = board_games_client.post(
        "/admin/board-games",
        json={"title": "Multiple Copies", "total_copies": 2},
        headers=user_headers,
    )
    assert created.status_code == 200
    game_id = created.json()["id"]
    return_date = (dtm.datetime.now(dtm.UTC).date() + dtm.timedelta(days=1)).isoformat()
    reservation_body = {"tg_alias": "@test_user_one", "return_date": return_date}
    reservation = board_games_client.post(
        f"/board-games/{game_id}/reservations", json=reservation_body, headers=user_headers
    )
    assert reservation.status_code == 200
    reservation_id = reservation.json()["id"]
    lent = board_games_client.patch(
        f"/admin/reservations/{reservation_id}",
        json={"status": "taken"},
        headers=user_headers,
    )
    assert lent.status_code == 200
    assert lent.json()["admin_comment"] is None

    duplicate = board_games_client.post(
        f"/board-games/{game_id}/reservations", json=reservation_body, headers=user_headers
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "You already have an active reservation for this board game"

    returned = board_games_client.patch(
        f"/admin/reservations/{reservation_id}", json={"status": "returned"}, headers=user_headers
    )
    assert returned.status_code == 200
    new_reservation = board_games_client.post(
        f"/board-games/{game_id}/reservations", json=reservation_body, headers=user_headers
    )
    assert new_reservation.status_code == 200
    assert new_reservation.json()["status"] == "reserved"
    assert new_reservation.json()["id"] != reservation_id


def test_admin_can_lend_reservation_and_see_admin_comment(
    board_games_client: TestClient,
    superadmin_headers: dict[str, str],
    user_headers: dict[str, str],
):
    make_admin(board_games_client, superadmin_headers)
    created = board_games_client.post(
        "/admin/board-games",
        json={"title": "Azul", "total_copies": 1},
        headers=user_headers,
    )
    assert created.status_code == 200
    assert created.json()["has_photo"] is False
    assert "photo_file_id" not in created.json()
    game_id = created.json()["id"]
    return_date = (dtm.datetime.now(dtm.UTC).date() + dtm.timedelta(days=1)).isoformat()
    reservation = board_games_client.post(
        f"/board-games/{game_id}/reservations",
        json={"tg_alias": "@test_user_one", "return_date": return_date},
        headers=user_headers,
    )
    reservation_id = reservation.json()["id"]

    current = board_games_client.get("/admin/reservations", params={"how": "current"}, headers=user_headers)

    assert current.status_code == 200
    assert current.json()[0]["id"] == reservation_id

    lent = board_games_client.patch(
        f"/admin/reservations/{reservation_id}",
        json={"status": "taken", "admin_comment": "Test User One"},
        headers=user_headers,
    )
    assert lent.status_code == 200
    assert lent.json()["status"] == "taken"
    assert lent.json()["admin_comment"] == "Test User One"

    edit_taken = board_games_client.patch(
        f"/users/me/reservations/{reservation_id}",
        json={"comments": "Cannot change taken reservation"},
        headers=user_headers,
    )
    assert edit_taken.status_code == 409
    assert edit_taken.json()["detail"] == "Only reservations in 'reserved' status can be edited"

    delete_taken = board_games_client.delete(f"/users/me/reservations/{reservation_id}", headers=user_headers)
    assert delete_taken.status_code == 409
    assert delete_taken.json()["detail"] == "Only reservations in 'reserved' status can be cancelled"

    current_after_lend = board_games_client.get("/admin/reservations", params={"how": "current"}, headers=user_headers)
    assert current_after_lend.status_code == 200
    assert current_after_lend.json()[0]["status"] == "taken"

    listed_admin_after_lend = board_games_client.get("/admin/board-games", headers=user_headers)
    assert listed_admin_after_lend.status_code == 200
    assert listed_admin_after_lend.json()[0]["available_in_storage"] == 0

    returned = board_games_client.patch(
        f"/admin/reservations/{reservation_id}",
        json={"status": "returned"},
        headers=user_headers,
    )
    assert returned.status_code == 200
    assert returned.json()["status"] == "returned"

    current_after_return = board_games_client.get(
        "/admin/reservations", params={"how": "current"}, headers=user_headers
    )
    assert current_after_return.status_code == 200
    assert current_after_return.json() == []

    listed_admin_after_return = board_games_client.get("/admin/board-games", headers=user_headers)
    assert listed_admin_after_return.status_code == 200
    assert listed_admin_after_return.json()[0]["available_in_storage"] == 1

    reservations = board_games_client.get("/users/me/reservations", params={"how": "all"}, headers=user_headers)
    assert reservations.status_code == 200
    assert reservations.json()[0]["admin_comment"] == "Test User One"

    edit_returned = board_games_client.patch(
        f"/users/me/reservations/{reservation_id}",
        json={"comments": "Cannot change returned reservation"},
        headers=user_headers,
    )
    assert edit_returned.status_code == 409
    assert edit_returned.json()["detail"] == "Only reservations in 'reserved' status can be edited"

    delete_returned = board_games_client.delete(f"/users/me/reservations/{reservation_id}", headers=user_headers)
    assert delete_returned.status_code == 409
    assert delete_returned.json()["detail"] == "Only reservations in 'reserved' status can be cancelled"

    deleted = board_games_client.delete(f"/admin/reservations/{reservation_id}", headers=user_headers)
    assert deleted.status_code == 200

    reservations_after_delete = board_games_client.get(
        "/users/me/reservations", params={"how": "all"}, headers=user_headers
    )
    assert reservations_after_delete.status_code == 200
    assert reservations_after_delete.json() == []


def test_non_admin_cannot_use_admin_routes(board_games_client: TestClient, user_headers: dict[str, str]):
    response = board_games_client.get("/admin/board-games", headers=user_headers)

    assert response.status_code == 403
    assert response.json()["detail"] == "You are not an admin in board games service"
