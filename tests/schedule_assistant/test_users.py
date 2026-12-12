import pytest
from httpx import ASGITransport, AsyncClient

from src.auth import Accept, Auth, UserClaims, UserJWT


@pytest.mark.asyncio
async def test_me_requires_auth(fastapi_test_client: AsyncClient) -> None:
    response = await fastapi_test_client.get("/me")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_me_returns_moderator_false(fastapi_app, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "src.schedule_assistant.dependencies.settings.moderator_emails",
        ["moderator@innopolis.university"],
    )

    async def fake_current_user() -> Auth:
        return Auth(UserClaims(uid="123", email="user@innopolis.university"), UserJWT())

    fastapi_app.dependency_overrides[Accept(UserJWT())] = fake_current_user
    try:
        async with AsyncClient(transport=ASGITransport(app=fastapi_app), base_url="http://test") as client:
            response = await client.get("/me")
    finally:
        fastapi_app.dependency_overrides.pop(Accept(UserJWT()))

    assert response.status_code == 200
    assert response.json() == {
        "email": "user@innopolis.university",
        "is_moderator": False,
    }


@pytest.mark.asyncio
async def test_me_returns_moderator_true(fastapi_app, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "src.schedule_assistant.dependencies.settings.moderator_emails",
        ["moderator@innopolis.university"],
    )

    async def fake_current_user() -> Auth:
        return Auth(UserClaims(uid="123", email="moderator@innopolis.university"), UserJWT())

    fastapi_app.dependency_overrides[Accept(UserJWT())] = fake_current_user
    try:
        async with AsyncClient(transport=ASGITransport(app=fastapi_app), base_url="http://test") as client:
            response = await client.get("/me")
    finally:
        fastapi_app.dependency_overrides.pop(Accept(UserJWT()))

    assert response.status_code == 200
    assert response.json() == {
        "email": "moderator@innopolis.university",
        "is_moderator": True,
    }
