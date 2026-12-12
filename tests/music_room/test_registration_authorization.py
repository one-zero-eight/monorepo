from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert, select

from src.music_room.exceptions import UserExists
from src.music_room.models import User
from src.music_room.modules.users.repository import SqlUserRepository
from src.music_room.modules.users.schemas import CreateUser, UserStatus, ViewUser
from tests.conftest_auth import MakeUserToken
from tests.music_room.conftest import ACTOR, REGISTERED_TELEGRAM_ID


@pytest.fixture
def profiles(music_room_client):
    async def read():
        async with music_room_client.app.state.sql_storage.sessionmaker() as session:
            users = (await session.scalars(select(User))).all()
            return [ViewUser.model_validate(user, from_attributes=True).model_dump(mode="json") for user in users]

    return lambda: music_room_client.portal.call(read)


@pytest.fixture
def other_accounts_user(monkeypatch: pytest.MonkeyPatch, inh_accounts_mock_users: dict) -> dict:
    user = deepcopy(inh_accounts_mock_users[ACTOR])
    user["id"] = "507f1f77bcf86cd799439099"
    user["innopolis_info"].update(email="music-room-other@innopolis.university", name="Other Student")
    user["telegram_info"].update(id=1002, username="other_student")
    monkeypatch.setitem(inh_accounts_mock_users, user["id"], user)
    return user


@pytest.mark.parametrize("source", ["user", "bot"])
@pytest.mark.parametrize("payload", ["absent", "query", "body"])
def test_registration_uses_authenticated_identity(
    music_room_client: TestClient,
    make_user_token: MakeUserToken,
    profiles,
    other_accounts_user: dict,
    source: str,
    payload: str,
    bot_user_headers,
):
    other = other_accounts_user
    forged_profile = {
        "telegram_id": other["telegram_info"]["id"],
        "email": other["innopolis_info"]["email"],
        "name": other["innopolis_info"]["name"],
        "alias": other["telegram_info"]["username"],
    }
    token = make_user_token(uid=ACTOR, email="guard-author@innopolis.university")
    headers = {"Authorization": f"Bearer {token}"} if source == "user" else bot_user_headers(REGISTERED_TELEGRAM_ID)
    response = music_room_client.post(
        "/auth/registration",
        headers=headers,
        params=forged_profile if payload == "query" else None,
        json=forged_profile if payload == "body" else None,
    )
    assert response.status_code == 200, response.text
    user = response.json()
    assert user["telegram_id"] == REGISTERED_TELEGRAM_ID
    assert user["email"] == "guard-author@innopolis.university"
    assert user["name"] == "Guard Author"
    assert user["alias"] == f"musician_{REGISTERED_TELEGRAM_ID}"
    assert user["status"] == "free"
    users = profiles()
    assert users == [user]


def test_user_without_linked_telegram_cannot_register_another_account(
    music_room_client: TestClient,
    make_user_token: MakeUserToken,
    profiles,
    other_accounts_user: dict,
):
    token = make_user_token(uid="507f1f77bcf86cd799439051", email="admin@innopolis.university")
    response = music_room_client.post(
        "/auth/registration", headers={"Authorization": f"Bearer {token}"}, params={"telegram_id": 1002}
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "User did not connect telegram in InNoHassle-Accounts"
    assert profiles() == []


@pytest.mark.parametrize("credentials", ["s2s_headers", "bot_headers"])
def test_registration_requires_an_acting_user(
    request: pytest.FixtureRequest,
    music_room_client: TestClient,
    profiles,
    other_accounts_user: dict,
    credentials: str,
):
    response = music_room_client.post(
        "/auth/registration", headers=request.getfixturevalue(credentials), params={"telegram_id": 1002}
    )
    assert response.status_code == 403
    assert profiles() == []


@pytest.mark.parametrize("source", ["user", "bot"])
@pytest.mark.parametrize("previous_telegram_id", [None, 4242])
def test_registration_rejects_existing_email_without_modifying_profile(
    music_room_client: TestClient,
    make_user_token: MakeUserToken,
    source: str,
    previous_telegram_id: int | None,
    bot_user_headers,
):
    assert music_room_client.portal is not None

    async def insert_existing_user() -> dict:
        async with music_room_client.app.state.sql_storage.sessionmaker() as session, session.begin():
            row = await session.execute(
                insert(User)
                .values(
                    name="Existing profile",
                    alias="existing_profile",
                    email="guard-author@innopolis.university",
                    telegram_id=previous_telegram_id,
                    status=UserStatus.MIDDLE,
                )
                .returning(User.__table__)
            )
            return dict(row.mappings().one())

    before = music_room_client.portal.call(insert_existing_user)
    token = make_user_token(uid=ACTOR, email="guard-author@innopolis.university")
    headers = {"Authorization": f"Bearer {token}"} if source == "user" else bot_user_headers(REGISTERED_TELEGRAM_ID)
    response = music_room_client.post("/auth/registration", headers=headers)
    assert response.status_code == 409, response.text
    assert response.json()["detail"] == "User is already registered"

    async def read_existing_user() -> list[dict]:
        async with music_room_client.app.state.sql_storage.sessionmaker() as session:
            rows = await session.execute(select(User.__table__))
            return [dict(row) for row in rows.mappings()]

    assert music_room_client.portal.call(read_existing_user) == [before]


@pytest.mark.parametrize("other_registered", [False, True])
@pytest.mark.parametrize(
    "query",
    [{}, {"telegram_id": 1002}, {"email": "music-room-other@innopolis.university"}, {"telegram_id": 4242}],
)
def test_user_cannot_enumerate_registration_state(
    music_room_client: TestClient,
    user_headers: dict,
    other_accounts_user: dict,
    other_registered: bool,
    query: dict,
    bot_user_headers,
):
    if other_registered:
        response = music_room_client.post("/auth/registration", headers=bot_user_headers(1002))
        assert response.status_code == 200, response.text
    response = music_room_client.get("/auth/is_user_exists", headers=user_headers, params=query)
    assert response.status_code == 403
    assert response.json() == {"detail": "Not enough permissions"}


def test_trusted_registration_lookups_remain_available(
    music_room_client: TestClient, registered_user: dict, bot_user_headers
):
    response = music_room_client.get(
        "/auth/is_user_exists",
        headers=bot_user_headers(REGISTERED_TELEGRAM_ID),
        params={"telegram_id": REGISTERED_TELEGRAM_ID},
    )
    assert response.status_code == 200
    assert response.json() is True
    assert (
        music_room_client.get(
            "/auth/is_user_exists", headers=bot_user_headers(REGISTERED_TELEGRAM_ID), params={"telegram_id": 1002}
        ).status_code
        == 403
    )


def test_concurrent_registrations_return_one_user_and_conflicts(
    music_room_client: TestClient, profiles, bot_user_headers
):
    def register() -> int:
        return music_room_client.post(
            "/auth/registration", headers=bot_user_headers(REGISTERED_TELEGRAM_ID)
        ).status_code

    with ThreadPoolExecutor(max_workers=8) as executor:
        statuses = list(executor.map(lambda _: register(), range(8)))
    assert Counter(statuses) == {200: 1, 409: 7}
    users = profiles()
    assert len(users) == 1
    assert users[0]["telegram_id"] == REGISTERED_TELEGRAM_ID


def test_duplicate_email_insert_is_atomic_and_preserves_existing_user(music_room_client: TestClient, profiles):
    assert music_room_client.portal is not None

    async def insert_duplicate() -> dict:
        async with music_room_client.app.state.sql_storage.sessionmaker() as session, session.begin():
            repository = SqlUserRepository(session)
            original = await repository.create(
                CreateUser(name="Original Profile", email="guard-author@innopolis.university", telegram_id=1001)
            )
            with pytest.raises(UserExists):
                await repository.create(
                    CreateUser(name="Replacement Profile", email="guard-author@innopolis.university", telegram_id=1002)
                )
            return original.model_dump(mode="json")

    original = music_room_client.portal.call(insert_duplicate)
    assert profiles() == [original]


def test_registration_contract_has_no_caller_selected_identity(music_room_client: TestClient):
    operation = music_room_client.get("/openapi.json").json()["paths"]["/auth/registration"]["post"]
    assert all(parameter["in"] == "header" for parameter in operation.get("parameters", []))
    assert "requestBody" not in operation
