from io import BytesIO

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from tests.events.conftest import CLUB_ID, CLUB_ID_2, CLUB_SLUG, CLUB_TITLE, CLUB_TITLE_2
from tests.events.helpers import (
    add_club_host,
    add_external_host,
    approve,
    assert_resolved_location,
    create_and_publish,
    create_draft,
    fill_locales,
    future_iso,
    submit,
)


def _white_png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (32, 32), color=(255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


def test_list_events_default_window(
    events_client: TestClient,
    user_headers: dict[str, str],
    superadmin_headers: dict[str, str],
):
    create_and_publish(events_client, user_headers, superadmin_headers)
    response = events_client.get("/events")
    assert response.status_code == 200
    events = response.json()
    assert len(events) == 1
    item = events[0]
    assert item["data"]["name"] == "Event en"
    assert "locales" not in item["data"]
    assert_resolved_location(item["data"]["location"], "108", on_map=True)
    assert item["enrolled_count"] == 0
    assert item["revision"] is None
    assert item["approved_by"] is None
    assert item["approved_at"] is None


def test_event_location_maps_url_for_known_title(
    events_client: TestClient,
    user_headers: dict[str, str],
    superadmin_headers: dict[str, str],
):
    draft = create_and_publish(events_client, user_headers, superadmin_headers, location="Main Hall")
    event = events_client.get(f"/events/{draft['id']}").json()
    assert_resolved_location(event["data"]["location"], "Main Hall", on_map=True)


def test_list_events_from_to_filters(
    events_client: TestClient,
    user_headers: dict[str, str],
    superadmin_headers: dict[str, str],
):
    create_and_publish(events_client, user_headers, superadmin_headers, starts_at=future_iso(5))
    create_and_publish(events_client, user_headers, superadmin_headers, starts_at=future_iso(20))

    response = events_client.get("/events", params={"from": future_iso(10), "to": future_iso(30)})
    assert response.status_code == 200
    assert len(response.json()) == 1


def test_list_events_excludes_events_outside_default_window(
    events_client: TestClient,
    user_headers: dict[str, str],
    superadmin_headers: dict[str, str],
):
    create_and_publish(events_client, user_headers, superadmin_headers, starts_at=future_iso(45))
    response = events_client.get("/events")
    assert response.status_code == 200
    assert response.json() == []

    in_window = events_client.get("/events", params={"from": future_iso(40), "to": future_iso(50)})
    assert in_window.status_code == 200
    assert len(in_window.json()) == 1


def test_get_event_optional_auth(
    events_client: TestClient,
    user_headers: dict[str, str],
    superadmin_headers: dict[str, str],
):
    draft = create_and_publish(events_client, user_headers, superadmin_headers)
    response = events_client.get(f"/events/{draft['id']}")
    assert response.status_code == 200
    event = response.json()
    assert event["creator_id"] == "507f1f77bcf86cd799439050"
    assert event["enrolled_count"] == 0
    assert event.get("enrolled") is None
    assert event.get("enrolled_emails") is None
    assert event.get("revision") is None
    assert event.get("approved_by") is None
    assert event["can_edit_draft"] is False
    hosts = event["data"]["hosts"]
    assert len(hosts) == 1
    assert hosts[0]["display_name"] == "One Zero Eight"
    assert hosts[0]["link"] is None
    assert hosts[0]["id"]


def test_get_event_can_edit_draft(
    events_client: TestClient,
    user_headers: dict[str, str],
    plain_user_headers: dict[str, str],
    superadmin_headers: dict[str, str],
):
    draft = create_and_publish(events_client, user_headers, superadmin_headers)

    as_author = events_client.get(f"/events/{draft['id']}", headers=user_headers).json()
    assert as_author["can_edit_draft"] is True

    as_other = events_client.get(f"/events/{draft['id']}", headers=plain_user_headers).json()
    assert as_other["can_edit_draft"] is False

    as_moderator = events_client.get(f"/events/{draft['id']}", headers=superadmin_headers).json()
    assert as_moderator["can_edit_draft"] is False


def test_events_host_resolves_club(
    events_client: TestClient,
    club_leader_headers: dict[str, str],
    superadmin_headers: dict[str, str],
):
    draft = create_and_publish(events_client, club_leader_headers, superadmin_headers, host="club")
    expected = {
        "display_name": CLUB_TITLE,
        "link": f"https://innohassle.ru/clubs/{CLUB_SLUG}",
    }

    detail = events_client.get(f"/events/{draft['id']}")
    assert detail.status_code == 200
    host = detail.json()["data"]["hosts"][0]
    assert host["display_name"] == expected["display_name"]
    assert host["link"] == expected["link"]
    assert host["id"]

    listed = events_client.get("/events")
    assert listed.status_code == 200
    listed_host = listed.json()[0]["data"]["hosts"][0]
    assert listed_host["display_name"] == expected["display_name"]
    assert listed_host["link"] == expected["link"]


def test_club_hosts_and_edit_access_use_one_catalog_request(
    events_client,
    club_moderator_headers,
    club_leader_headers,
    superadmin_headers,
    mock_clubs_service,
):
    event_id = create_draft(events_client, club_moderator_headers)["id"]
    for club_id in (CLUB_ID, CLUB_ID_2):
        add_club_host(events_client, event_id, club_moderator_headers, club_id)
    fill_locales(events_client, event_id, club_moderator_headers)
    submit(events_client, event_id, club_moderator_headers)
    approve(events_client, event_id, superadmin_headers)

    before = len(mock_clubs_service.calls)
    response = events_client.get(f"/events/{event_id}", headers=club_leader_headers)
    assert response.status_code == 200
    assert response.json()["can_edit_draft"] is True
    assert [host["display_name"] for host in response.json()["data"]["hosts"]] == [CLUB_TITLE, CLUB_TITLE_2]
    assert len(mock_clubs_service.calls) == before + 1


def test_enroll_and_unenroll(events_client: TestClient, user_headers: dict[str, str], superadmin_headers):
    draft = create_and_publish(events_client, user_headers, superadmin_headers)

    enrolled = events_client.post(f"/events/{draft['id']}/enroll", headers=user_headers)
    assert enrolled.status_code == 200
    assert enrolled.json()["enrolled"] is True
    assert enrolled.json()["enrolled_count"] == 1

    again = events_client.post(f"/events/{draft['id']}/enroll", headers=user_headers)
    assert again.status_code == 200
    assert again.json()["enrolled_count"] == 1

    unenrolled = events_client.post(f"/events/{draft['id']}/unenroll", headers=user_headers)
    assert unenrolled.status_code == 200
    assert unenrolled.json()["enrolled"] is False
    assert unenrolled.json()["enrolled_count"] == 0


@pytest.mark.parametrize("host", ["external", "club"])
def test_enrollment_survives_clubs_outage(
    events_client,
    user_headers,
    club_leader_headers,
    superadmin_headers,
    plain_user_headers,
    host,
    monkeypatch,
    mock_clubs_service,
):
    author = club_leader_headers if host == "club" else user_headers
    draft = create_and_publish(events_client, author, superadmin_headers, host=host)
    path = f"/events/{draft['id']}"
    before = len(mock_clubs_service.calls)
    monkeypatch.setattr(mock_clubs_service["catalog"], "side_effect", httpx.ConnectError("Clubs offline"))
    for method, suffix, enrolled in [("GET", "", False), ("POST", "/enroll", True), ("POST", "/unenroll", False)]:
        response = events_client.request(method, path + suffix, headers=plain_user_headers)
        assert response.status_code == 200
        assert response.json()["enrolled"] is enrolled
        assert response.json()["can_edit_draft"] is False
        assert len(response.json()["data"]["hosts"]) == (0 if host == "club" else 1)
    assert len(mock_clubs_service.calls) == before + (3 if host == "club" else 0)


def test_enroll_respects_capacity(
    events_client: TestClient,
    user_headers: dict[str, str],
    plain_user_headers: dict[str, str],
    superadmin_headers: dict[str, str],
):
    draft = create_and_publish(
        events_client,
        user_headers,
        superadmin_headers,
        enrollment={"type": "internal", "capacity": 1},
    )
    assert events_client.post(f"/events/{draft['id']}/enroll", headers=user_headers).status_code == 200
    full = events_client.post(f"/events/{draft['id']}/enroll", headers=plain_user_headers)
    assert full.status_code == 400
    assert "capacity" in full.json()["detail"]


def test_enroll_requires_auth(events_client: TestClient, user_headers: dict[str, str], superadmin_headers):
    draft = create_and_publish(events_client, user_headers, superadmin_headers)
    response = events_client.post(f"/events/{draft['id']}/enroll")
    assert response.status_code == 401


def test_event_visibility_for_author_and_moderator(
    events_client: TestClient,
    user_headers: dict[str, str],
    superadmin_headers: dict[str, str],
    plain_user_headers: dict[str, str],
):
    draft = create_and_publish(events_client, user_headers, superadmin_headers)
    events_client.post(f"/events/{draft['id']}/enroll", headers=user_headers)

    as_author = events_client.get(f"/events/{draft['id']}", headers=user_headers).json()
    assert as_author["enrolled_emails"] == ["test-user-1@innopolis.university"]
    assert as_author["revision"] is not None
    assert as_author["approved_at"] is not None
    assert as_author["approved_by"] is None

    as_moderator = events_client.get(f"/events/{draft['id']}", headers=superadmin_headers).json()
    assert as_moderator["approved_by"] == "admin@innopolis.university"
    assert as_moderator["enrolled_emails"] == ["test-user-1@innopolis.university"]

    as_plain_user = events_client.get(f"/events/{draft['id']}", headers=plain_user_headers).json()
    assert as_plain_user["enrolled_emails"] == ["test-user-1@innopolis.university"]
    assert as_plain_user["revision"] is None
    assert as_plain_user["approved_at"] is None
    assert as_plain_user["approved_by"] is None


def test_unpublish_by_moderator(
    events_client: TestClient,
    user_headers: dict[str, str],
    superadmin_headers: dict[str, str],
    plain_user_headers: dict[str, str],
):
    draft = create_and_publish(events_client, user_headers, superadmin_headers)

    forbidden = events_client.delete(f"/events/{draft['id']}", headers=plain_user_headers)
    assert forbidden.status_code == 403

    response = events_client.delete(f"/events/{draft['id']}", headers=superadmin_headers)
    assert response.status_code == 200
    assert events_client.get(f"/events/{draft['id']}").status_code == 404

    draft_view = events_client.get(f"/drafts/{draft['id']}", headers=user_headers).json()
    assert draft_view["status"] == "unpublished"


def test_event_image_redirect(
    events_client: TestClient,
    user_headers: dict[str, str],
    superadmin_headers: dict[str, str],
):
    draft = create_draft(events_client, user_headers)
    upload = events_client.post(
        f"/drafts/{draft['id']}/image",
        files={"image_file": ("image.png", _white_png(), "image/png")},
        headers=user_headers,
    )
    assert upload.status_code == 200
    image_id = upload.json()["image_id"]

    add_external_host(events_client, draft["id"], user_headers)
    fill_locales(events_client, draft["id"], user_headers)
    submit(events_client, draft["id"], user_headers)
    events_client.post(f"/submissions/{draft['id']}/approve", json={"feedback": ""}, headers=superadmin_headers)

    response = events_client.get(f"/events/{draft['id']}/image", follow_redirects=False)
    assert response.status_code == 307
    assert image_id in response.headers["location"]

    no_image = create_and_publish(events_client, user_headers, superadmin_headers)
    missing = events_client.get(f"/events/{no_image['id']}/image", follow_redirects=False)
    assert missing.status_code == 404


@pytest.mark.parametrize("capacity", [1, 2])
def test_concurrent_enrollment_is_atomic(events_client, user_headers, plain_user_headers, superadmin_headers, capacity):
    from concurrent.futures import ThreadPoolExecutor

    event = create_and_publish(
        events_client, user_headers, superadmin_headers, enrollment={"type": "internal", "capacity": capacity}
    )
    path = f"/events/{event['id']}"

    def post_concurrently(action):
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [
                pool.submit(events_client.post, f"{path}/{action}", headers=h)
                for h in (user_headers, plain_user_headers)
            ]
            return sorted(request.result().status_code for request in requests)

    assert post_concurrently("enroll") == ([200, 400] if capacity == 1 else [200, 200])
    assert events_client.get(path).json()["enrolled_count"] == capacity
    assert post_concurrently("unenroll") == [200, 200]
    assert events_client.get(path).json()["enrolled_count"] == 0
