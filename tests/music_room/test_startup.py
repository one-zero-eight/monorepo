from fastapi.testclient import TestClient

from tests.metrics import assert_metrics_contract


def test_music_room_app_startup(music_room_client: TestClient):
    response = music_room_client.get("/openapi.json")
    assert response.status_code == 200
    assert response.json()["info"]["title"] == "InNoHassle Music room API"
    assert_metrics_contract(music_room_client, "music_room")


def test_music_room_openapi_keeps_public_paths(music_room_client: TestClient):
    paths = music_room_client.get("/openapi.json").json()["paths"]
    assert set(paths) == {
        "/auth/registration",
        "/auth/is_user_exists",
        "/music-room.ics",
        "/s2s/music-room.ics",
        "/s2s/users/user_id",
        "/s2s/users/{local_user_id}/bookings.ics",
        "/s2s/users/export",
        "/users/{user_id}/bookings.ics",
        "/bookings/",
        "/bookings/{booking_id}",
        "/bookings/my_bookings",
        "/bookings/form_schedule",
        "/bookings/daily_bookings",
        "/users/export",
        "/users/",
        "/users/me",
        "/users/me/fill_profile",
        "/users/me/remaining_weekly_hours",
        "/users/me/remaining_daily_hours",
        "/users/user_id",
        "/users/sync_telegram_alias",
        "/users/get_user",
        "/users/set_status",
        "/users/is_using_music_room",
    }
