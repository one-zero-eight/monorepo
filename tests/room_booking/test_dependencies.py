from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def mock_list_auto_bookings(monkeypatch: pytest.MonkeyPatch):
    from src.room_booking.modules.bmp import routes as bmp_routes

    mock = MagicMock(return_value=[])
    monkeypatch.setattr(bmp_routes.bmp_repository, "list_bookings", mock)
    return mock


def test_rooms_requires_auth(room_booking_client: TestClient):
    response = room_booking_client.get("/rooms/")
    assert response.status_code == 401
    assert response.json()["detail"] == "Credentials not provided"


def test_rooms_wrong_bearer(room_booking_client: TestClient):
    response = room_booking_client.get("/rooms/", headers={"Authorization": "Bearer wrong-token"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Unable to verify credentials"


def test_rooms_with_jwt(room_booking_client: TestClient, user_headers: dict[str, str]):
    response = room_booking_client.get("/rooms/", headers=user_headers)
    assert response.status_code == 200
    room_ids = {room["id"] for room in response.json()}
    assert "3.1" in room_ids
    assert "107" not in room_ids


def test_rooms_with_service_grant(room_booking_client: TestClient, service_headers: dict[str, str]):
    response = room_booking_client.get("/s2s/rooms/", headers=service_headers)
    assert response.status_code == 200


BMP_LIST = "/s2s/bmp/bookings?start=2026-09-01T00:00:00%2B03:00&end=2026-09-02T00:00:00%2B03:00"


def test_bmp_requires_service_grant(room_booking_client: TestClient):
    response = room_booking_client.get(BMP_LIST)
    assert response.status_code == 401


def test_bmp_rejects_jwt(room_booking_client: TestClient, user_headers: dict[str, str]):
    response = room_booking_client.get(BMP_LIST, headers=user_headers)
    assert response.status_code == 403


def test_bmp_accepts_service_grant(
    room_booking_client: TestClient,
    service_headers: dict[str, str],
    mock_list_auto_bookings: MagicMock,
):
    response = room_booking_client.get(BMP_LIST, headers=service_headers)
    assert response.status_code == 200
    assert response.json() == []
    mock_list_auto_bookings.assert_called_once()
