from unittest.mock import Mock

import pytest
from fastapi import FastAPI, HTTPException
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_app_is_running(fastapi_test_client: AsyncClient) -> None:
    response = await fastapi_test_client.get("/", follow_redirects=True)
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_auth_failed(fastapi_test_client: AsyncClient) -> None:
    response = await fastapi_test_client.post("/parser/parse-location-string", params={"location_string": "107"})
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.asyncio
async def test_auth_success(
    authenticated_client: AsyncClient,
) -> None:
    response = await authenticated_client.post(
        url="/parser/parse-location-string",
        params={"location_string": "107"},
    )
    assert response.status_code == 200


@pytest.mark.asyncio
async def test_booking_review_requires_term(
    authenticated_client: AsyncClient,
    bookings_repo,
    mock_booking_client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", ["test@test.com"])
    response = await authenticated_client.get("/terms/missing/bookings/review")
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_disabled_room_booking_does_not_resume_jobs(monkeypatch, tmp_path):
    from pydantic import SecretStr

    from src.schedule_assistant import app
    from src.schedule_assistant.modules.bookings import jobs

    resume = Mock()
    monkeypatch.setattr(app.settings, "db_url", SecretStr(f"sqlite:///{tmp_path}/assistant.db"))
    monkeypatch.setattr(app.settings.room_booking_integration, "enabled", False)
    monkeypatch.setattr(app, "service_http", Mock(side_effect=AssertionError("disabled client opened")))
    monkeypatch.setattr(jobs, "resume_jobs", resume)
    api = FastAPI()
    async with app.lifespan(api):
        with pytest.raises(HTTPException) as error:
            await api.state.booking_client.get_rooms()
        assert error.value.status_code == 503
    resume.assert_not_called()
