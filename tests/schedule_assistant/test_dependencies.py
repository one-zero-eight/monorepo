import pytest
from fastapi import HTTPException

from src.auth import Auth, UserClaims, UserJWT
from src.schedule_assistant.dependencies import is_moderator, verify_moderator_dep


@pytest.mark.parametrize(
    ("email", "moderators", "expected"),
    [
        ("alice@innopolis.university", ["alice@innopolis.university"], True),
        ("Alice@Innopolis.University", ["alice@innopolis.university"], True),
        ("bob@innopolis.university", ["alice@innopolis.university"], False),
    ],
)
def test_is_moderator(email: str, moderators: list[str], expected: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.schedule_assistant.dependencies.settings.moderator_emails", moderators)
    auth = Auth(UserClaims(uid="123", email=email), UserJWT())
    assert is_moderator(auth) is expected


@pytest.mark.asyncio
async def test_verify_moderator_dep_rejects_non_moderator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "src.schedule_assistant.dependencies.settings.moderator_emails", ["moderator@innopolis.university"]
    )
    user = UserClaims(uid="1", email="user@innopolis.university")

    with pytest.raises(HTTPException) as exc_info:
        await verify_moderator_dep(Auth(user, UserJWT()))

    assert exc_info.value.status_code == 403


@pytest.mark.asyncio
async def test_verify_moderator_dep_allows_moderator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "src.schedule_assistant.dependencies.settings.moderator_emails", ["moderator@innopolis.university"]
    )
    user = UserClaims(uid="1", email="moderator@innopolis.university")

    result = await verify_moderator_dep(Auth(user, UserJWT()))

    assert result == Auth(user, UserJWT())
