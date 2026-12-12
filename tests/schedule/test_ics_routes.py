import datetime as dtm

import httpx
import icalendar
import pytest
import respx
from fastapi.testclient import TestClient

from tests.schedule.conftest import create_event_group

EVENT_ID = "507f1f77bcf86cd799439011"
EVENT_ICS = (
    "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
    f"UID:event-{EVENT_ID}@innohassle.ru\r\n"
    "DTSTART;VALUE=DATE:20250101\r\nDTEND;VALUE=DATE:20250102\r\n"
    "SUMMARY:Enrolled event — событие\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
)


def test_personal_all_ics_requires_auth(schedule_client: TestClient):
    response = schedule_client.get("/users/me/all.ics")
    assert response.status_code == 401


def test_personal_all_ics_with_favorites(
    schedule_client: TestClient,
    parser_headers: dict[str, str],
    user_headers: dict[str, str],
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
):
    from src.schedule.config import settings

    ics_dir = tmp_path / "ics"
    ics_dir.mkdir()
    ics_path = ics_dir / "favorite.ics"
    ics_path.write_text(
        "BEGIN:VCALENDAR\nVERSION:2.0\nX-WR-CALNAME:Test Calendar\nBEGIN:VEVENT\nUID:test@example.com\n"
        "DTSTART:20250101T100000Z\nDTEND:20250101T110000Z\nSUMMARY:Test\nEND:VEVENT\nEND:VCALENDAR\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "predefined_dir", tmp_path)

    group = create_event_group(
        schedule_client,
        parser_headers,
        alias="ics-favorite-group",
        path="favorite.ics",
    )
    schedule_client.get("/users/me", headers=user_headers)
    schedule_client.post("/users/me/favorites", params={"group_alias": group["alias"]}, headers=user_headers)

    response = schedule_client.get("/users/me/all.ics", headers=user_headers)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/calendar")
    body = b"".join(response.iter_bytes())
    assert b"BEGIN:VCALENDAR" in body


@pytest.mark.parametrize("path", ["/events.ics", "/workshops.ics"])
def test_events_ics_not_configured(schedule_client: TestClient, path: str, monkeypatch):
    monkeypatch.setattr(schedule_client.app.state, "events", None)
    response = schedule_client.get(path)
    assert response.status_code == 503
    assert response.json()["detail"] == "Events integration is disabled"


@pytest.mark.parametrize("path", ["/events.ics", "/workshops.ics"])
def test_events_ics_proxies_api(schedule_client: TestClient, path: str):

    api_url = "https://events.test"

    with respx.mock(assert_all_called=True) as mock:
        route = mock.get(f"{api_url}/events.ics").mock(return_value=httpx.Response(200, text=EVENT_ICS))
        response = schedule_client.get(path)

    assert route.calls[0].request.headers["authorization"] == "Bearer local-test-token"
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/calendar")
    assert response.content == EVENT_ICS.encode("utf-8")


@pytest.mark.parametrize("path", ["/users/me/events.ics", "/users/me/workshops.ics"])
@pytest.mark.parametrize("enrolled", [True, False])
def test_personal_events_ics(
    schedule_client: TestClient,
    user_headers: dict[str, str],
    path: str,
    enrolled: bool,
):

    content = EVENT_ICS if enrolled else "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get("https://events.test/s2s/users/test-user-1%40innopolis.university/events.ics").respond(
            200, text=content
        )
        response = schedule_client.get(path, headers=user_headers)

    assert route.calls[0].request.headers["authorization"] == "Bearer local-test-token"
    assert response.status_code == 200
    assert response.content == content.encode("utf-8")
    events = icalendar.Calendar.from_ical(response.content).walk("VEVENT")
    if not enrolled:
        assert events == []
        return
    event = events[0]
    assert str(event["uid"]) == f"event-{EVENT_ID}@innohassle.ru"
    assert event.decoded("dtstart") == dtm.date(2025, 1, 1)
    assert event.decoded("dtend") == dtm.date(2025, 1, 2)


@pytest.mark.parametrize("path_suffix", ["events.ics", "workshops.ics"])
@pytest.mark.parametrize("key_path_suffix", ["events.ics", "workshops.ics"])
def test_user_events_ics_aliases_use_events_key(
    schedule_client: TestClient,
    user_headers: dict[str, str],
    path_suffix: str,
    key_path_suffix: str,
):

    user_id = schedule_client.get("/users/me", headers=user_headers).json()["id"]
    canonical_path = f"/users/{user_id}/events.ics"
    key_response = schedule_client.post(
        "/users/me/get-schedule-access-key",
        params={"resource_path": f"/users/{user_id}/{key_path_suffix}"},
        headers=user_headers,
    )
    assert key_response.status_code == 200
    assert key_response.json()["access_key"]["resource_path"] == canonical_path
    access_key = key_response.json()["access_key"]["access_key"]
    path = f"/users/{user_id}/{path_suffix}"

    assert schedule_client.get(path, params={"access_key": "wrong"}).status_code == 403
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://events.test/s2s/users/test-user-1%40innopolis.university/events.ics").respond(
            200, text=EVENT_ICS
        )
        response = schedule_client.get(path, params={"access_key": access_key})

    assert response.status_code == 200
    assert b"Enrolled event" in response.content


def test_events_ics_aliases_in_openapi(schedule_client: TestClient):
    paths = schedule_client.get("/openapi.json").json()["paths"]
    assert "/events.ics" in paths
    assert "/users/me/events.ics" in paths
    assert "/users/{user_id}/events.ics" in paths
    assert "/workshops.ics" not in paths
    assert "/users/me/workshops.ics" not in paths
    assert "/users/{user_id}/workshops.ics" not in paths


def test_music_room_ics_not_configured(schedule_client: TestClient, monkeypatch):
    monkeypatch.setattr(schedule_client.app.state, "music_room", None)
    response = schedule_client.get("/music-room.ics")
    assert response.status_code == 503
    assert response.json()["detail"] == "Music Room integration is disabled"


def test_music_room_ics_proxies_api(schedule_client: TestClient):

    api_url = "https://music-room.test/v0"

    ical = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\nUID:music@example.com\n"
        "DTSTART:20250101T100000Z\nDTEND:20250101T110000Z\nSUMMARY:Room\nEND:VEVENT\nEND:VCALENDAR\n"
    )

    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{api_url}/music-room.ics").mock(return_value=httpx.Response(200, text=ical))
        response = schedule_client.get("/music-room.ics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/calendar")
    body = b"".join(response.iter_bytes())
    assert b"BEGIN:VCALENDAR" in body


def test_event_group_alias_ics_from_disk(
    schedule_client: TestClient,
    parser_headers: dict[str, str],
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
):
    from src.schedule.config import settings

    ics_dir = tmp_path / "ics"
    ics_dir.mkdir()
    ics_path = ics_dir / "group.ics"
    ics_path.write_text(
        "BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\nUID:group@example.com\n"
        "DTSTART:20250101T100000Z\nDTEND:20250101T110000Z\nSUMMARY:Group\nEND:VEVENT\nEND:VCALENDAR\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "predefined_dir", tmp_path)

    create_event_group(
        schedule_client,
        parser_headers,
        alias="disk-ics-group",
        path="group.ics",
    )

    response = schedule_client.get(
        "/disk-ics-group.ics",
        params={"user_id": 1, "export_type": "default"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/calendar")
    assert b"BEGIN:VCALENDAR" in response.content


def test_local_group_ics_keeps_english_for_assistant_member(
    schedule_client: TestClient,
    parser_headers: dict[str, str],
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
):
    ics_dir = tmp_path / "ics"
    ics_dir.mkdir()
    (ics_dir / "core.ics").write_text(
        "BEGIN:VCALENDAR\nVERSION:2.0\n"
        "BEGIN:VEVENT\nUID:core@example.com\nDTSTART:20260901T104000Z\nDTEND:20260901T121000Z\n"
        "SUMMARY:Algorithms\nEND:VEVENT\n"
        "BEGIN:VEVENT\nUID:english@example.com\nDTSTART:20260901T142000Z\nDTEND:20260901T155000Z\n"
        "SUMMARY:English for Academic Purposes I\nEND:VEVENT\nEND:VCALENDAR\n",
        encoding="utf-8",
    )
    from src.schedule.config import settings

    monkeypatch.setattr(settings, "predefined_dir", tmp_path)
    create_event_group(schedule_client, parser_headers, alias="core-group", path="core.ics")
    response = schedule_client.get(
        "/core-group.ics",
        params={"user_id": 206527, "export_type": "url"},
    )

    assert response.status_code == 200
    assert b"Algorithms" in response.content
    assert b"English for Academic Purposes" in response.content


def test_event_group_alias_ics_from_assistant(
    schedule_client: TestClient,
    schedule_assistant,
):
    api_url = "https://assistant.test"
    ical = "BEGIN:VCALENDAR\nVERSION:2.0\nEND:VCALENDAR\n"
    with respx.mock(assert_all_called=True) as mock:
        route = mock.get(f"{api_url}/s2s/event-groups/virtual-group/schedule.ics").mock(
            return_value=httpx.Response(200, text=ical)
        )
        response = schedule_client.get(
            "/virtual-group.ics",
            params={"user_id": 1, "export_type": "default"},
        )

    local_credential = "local-test-token"
    assert route.calls[0].request.headers["authorization"] == f"Bearer {local_credential}"
    assert response.status_code == 200
    assert response.content.startswith(b"BEGIN:VCALENDAR")


def test_personal_ics_merges_local_and_assistant_groups(
    schedule_client: TestClient,
    parser_headers: dict[str, str],
    user_headers: dict[str, str],
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    schedule_assistant,
):
    from src.schedule.config import settings

    ics_dir = tmp_path / "ics"
    ics_dir.mkdir()
    (ics_dir / "local.ics").write_text(
        "BEGIN:VCALENDAR\nVERSION:2.0\nX-WR-CALNAME:Local\nBEGIN:VEVENT\nUID:local@example.com\n"
        "DTSTART:20250101T100000Z\nDTEND:20250101T110000Z\nSUMMARY:Local\nEND:VEVENT\nEND:VCALENDAR\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "predefined_dir", tmp_path)
    api_url = "https://assistant.test"
    local = create_event_group(schedule_client, parser_headers, alias="local-group", path="local.ics")
    schedule_client.post(
        "/users/me/favorites",
        params={"group_alias": local["alias"]},
        headers=user_headers,
    )
    external = "BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\nUID:virtual@example.com\nDTSTART:20250101T120000Z\nDTEND:20250101T130000Z\nSUMMARY:Virtual\nEND:VEVENT\nEND:VCALENDAR\n"

    with respx.mock(assert_all_called=True) as mock:
        groups_route = mock.get(f"{api_url}/s2s/event-groups").mock(
            return_value=httpx.Response(
                200,
                json={
                    "event_groups": [
                        {
                            "id": None,
                            "alias": "virtual-group",
                            "name": "Virtual",
                            "description": "",
                            "group_code": None,
                            "instructor_id": None,
                        }
                    ]
                },
            )
        )
        schedule_client.post(
            "/users/me/favorites",
            params={"group_alias": "virtual-group"},
            headers=user_headers,
        )
        batch_route = mock.post(f"{api_url}/s2s/event-groups/schedule.ics").mock(
            return_value=httpx.Response(200, text=external)
        )
        mock.get(f"{api_url}/s2s/users/test-user-1@innopolis.university/predefined").mock(
            return_value=httpx.Response(200, json={"event_groups": []})
        )
        response = schedule_client.get("/users/me/all.ics", headers=user_headers)

    assert groups_route.called
    assert batch_route.calls[0].request.content == b'{"aliases":["virtual-group"]}'
    assert response.status_code == 200
    assert b"local@example.com" in response.content
    assert b"virtual@example.com" in response.content


def test_personal_ics_keeps_local_and_assistant_english(
    schedule_client: TestClient,
    parser_headers: dict[str, str],
    user_headers: dict[str, str],
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    schedule_assistant,
):
    from src.schedule.config import settings

    ics_dir = tmp_path / "ics"
    ics_dir.mkdir()
    (ics_dir / "core.ics").write_text(
        "BEGIN:VCALENDAR\nVERSION:2.0\nX-WR-CALNAME:Core\n"
        "BEGIN:VEVENT\nUID:core@example.com\nDTSTART:20260901T104000Z\nDTEND:20260901T121000Z\n"
        "SUMMARY:Algorithms\nEND:VEVENT\n"
        "BEGIN:VEVENT\nUID:old-english@example.com\nDTSTART:20260901T142000Z\nDTEND:20260901T155000Z\n"
        "SUMMARY:English for Academic Purposes I\nEND:VEVENT\nEND:VCALENDAR\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "predefined_dir", tmp_path)
    api_url = "https://assistant.test"
    local = create_event_group(schedule_client, parser_headers, alias="core-group", path="core.ics")
    schedule_client.post(
        "/users/me/favorites",
        params={"group_alias": local["alias"]},
        headers=user_headers,
    )
    external = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\nUID:new-english@example.com\n"
        "DTSTART:20260901T124000Z\nDTEND:20260901T141000Z\n"
        "SUMMARY:Academic Writing and Argumentation I (class)\nEND:VEVENT\nEND:VCALENDAR\n"
    )

    with respx.mock(assert_all_called=True) as mock:
        mock.get(f"{api_url}/s2s/users/test-user-1@innopolis.university/predefined").mock(
            return_value=httpx.Response(
                200,
                json={"event_groups": ["english-awa-i-1"]},
            )
        )
        mock.post(f"{api_url}/s2s/event-groups/schedule.ics").mock(return_value=httpx.Response(200, text=external))
        response = schedule_client.get("/users/me/all.ics", headers=user_headers)

    assert response.status_code == 200
    assert b"core@example.com" in response.content
    assert b"old-english@example.com" in response.content
    assert b"new-english@example.com" in response.content


def test_personal_ics_propagates_assistant_failure(
    schedule_client: TestClient,
    user_headers: dict[str, str],
    schedule_assistant,
):
    api_url = "https://assistant.test"
    with respx.mock(assert_all_called=True) as mock:
        mock.get(f"{api_url}/s2s/event-groups").mock(
            return_value=httpx.Response(
                200,
                json={
                    "event_groups": [
                        {
                            "id": None,
                            "alias": "virtual-group",
                            "name": "Virtual",
                            "description": "",
                            "group_code": None,
                            "instructor_id": None,
                        }
                    ]
                },
            )
        )
        schedule_client.post(
            "/users/me/favorites",
            params={"group_alias": "virtual-group"},
            headers=user_headers,
        )
        mock.post(f"{api_url}/s2s/event-groups/schedule.ics").mock(return_value=httpx.Response(503, text="unavailable"))
        mock.get(f"{api_url}/s2s/users/test-user-1@innopolis.university/predefined").mock(
            return_value=httpx.Response(200, json={"event_groups": []})
        )
        response = schedule_client.get("/users/me/all.ics", headers=user_headers)

    assert response.status_code == 502
    assert response.json()["detail"] == "Schedule Assistant request failed with status 503"


def test_unknown_event_group_returns_404_when_assistant_does_not_have_it(
    schedule_client: TestClient,
    schedule_assistant,
):
    api_url = "https://assistant.test"
    with respx.mock(assert_all_called=True) as mock:
        mock.get(f"{api_url}/s2s/event-groups/old-group/schedule.ics").mock(
            return_value=httpx.Response(404, json={"detail": "Event group not found"})
        )

        response = schedule_client.get(
            "/old-group.ics",
            params={"user_id": 1, "export_type": "url"},
        )

    assert response.status_code == 404
    assert response.json()["detail"] == "Event group not found"


def test_linked_feed_key_is_bound_to_owner_and_alias(schedule_client, user_headers, auth_header_factory, monkeypatch):
    from src.schedule.modules.ics import routes

    calls = []

    async def calendar(url):
        calls.append(url)
        yield EVENT_ICS.encode()

    monkeypatch.setattr(routes, "generate_ics_from_url", calendar)
    user_id = schedule_client.get("/users/me", headers=user_headers).json()["id"]
    path = f"/users/{user_id}/linked/one.ics"
    for alias in ("one", "two"):
        response = schedule_client.post(
            "/users/me/linked",
            json={"alias": alias, "name": alias, "url": f"https://calendar.test/{alias}"},
            headers=user_headers,
        )
        assert response.status_code == 200

    def key_for(headers):
        response = schedule_client.post(
            "/users/me/get-schedule-access-key", params={"resource_path": path}, headers=headers
        )
        return response.json()["access_key"]["access_key"]

    other = auth_header_factory("507f1f77bcf86cd799439012", "other@innopolis.university")
    key = key_for(user_headers)
    assert schedule_client.get(path).status_code == 422
    assert schedule_client.get(path, params={"access_key": key_for(other)}).status_code == 403
    assert schedule_client.get(path.replace("one.ics", "two.ics"), params={"access_key": key}).status_code == 403
    assert not calls
    assert (
        schedule_client.get(path, params={"access_key": key}, headers={"Authorization": "Bearer expired"}).content
        == EVENT_ICS.encode()
    )
    assert calls == ["https://calendar.test/one"]


def test_moodle_token_stays_server_side_for_both_feeds(schedule_client, user_headers, monkeypatch):
    from urllib.parse import parse_qs, urlparse

    from src.schedule.modules.ics import utils

    async def calendar(url):
        query = parse_qs(urlparse(url).query)
        assert query["userid"] == ["42"]
        assert query["authtoken"] == ["test+token"]
        yield b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"

    monkeypatch.setattr(utils, "generate_ics_from_url", calendar)
    assert schedule_client.get("/users/me/moodle.ics", headers=user_headers).status_code == 404
    result = schedule_client.post(
        "/users/me/set-moodle",
        headers=user_headers,
        params={"moodle_userid": 42, "moodle_calendar_authtoken": "test+token"},
    )
    assert result.status_code == 200
    me = schedule_client.get("/users/me", headers=user_headers).json()
    path = f"/users/{me['id']}/moodle.ics"
    key = schedule_client.post(
        "/users/me/get-schedule-access-key", params={"resource_path": path}, headers=user_headers
    ).json()["access_key"]["access_key"]
    own = schedule_client.get("/users/me/moodle.ics", headers=user_headers)
    assert own.status_code == 200 and "test+token" not in own.text
    assert schedule_client.get(path, params={"access_key": key}).content == own.content
