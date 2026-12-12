"""Profiles and quotas. ADMIN and LORD can export users; only ADMIN can change status."""

import datetime as dtm
from typing import Annotated, cast

from fastapi import APIRouter, Query, Response
from fastapi.responses import JSONResponse
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from sqlalchemy.exc import NoResultFound

from src.common_datetime import moscow_today
from src.music_room.dependencies import ActorDep, BotActorDep, UserRepoDep, check_lookup, require_role
from src.music_room.exceptions import ForbiddenException
from src.music_room.modules.users.schemas import FillUserProfile, SyncTelegramAliasRequest, UserStatus, ViewUser
from src.music_room.modules.users.service import DOCX_MEDIA_TYPE, export_users

router = APIRouter(tags=["Users"], route_class=AutoDeriveResponsesAPIRoute)
ADMIN_ROLES = frozenset({UserStatus.LORD, UserStatus.ADMIN})


@router.get(
    "/users/export",
    responses={200: {"content": {DOCX_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}}}},
    response_class=Response,
)
async def get_list_of_all_users(user_repo: UserRepoDep, verified: BotActorDep) -> Response:
    await require_role(verified, user_repo, ADMIN_ROLES)
    verified.auth.audit_target("music-room.export-users", {"requester": verified.user_id})
    return await export_users(user_repo)


@router.get("/users/")
async def get_all_users(user_repo: UserRepoDep, verification: BotActorDep) -> list[ViewUser]:
    await require_role(verification, user_repo, ADMIN_ROLES)
    return await user_repo.get_all_users()


@router.get("/users/me")
async def get_me(user_repo: UserRepoDep, verified: ActorDep) -> ViewUser:
    return cast(ViewUser, await user_repo.get_user(verified.user_id))


@router.post("/users/me/fill_profile")
async def fill_profile(user_repo: UserRepoDep, user: FillUserProfile, verified: BotActorDep) -> ViewUser:
    verified.auth.audit_target("music-room.fill-profile", {"user_id": verified.user_id})
    return await user_repo.fill_profile(verified.user_id, user)


@router.get("/users/me/remaining_weekly_hours")
async def get_remaining_weekly_hours(
    user_repo: UserRepoDep,
    verified: ActorDep,
    date: Annotated[
        dtm.date | None, Query(description="Date for quota calculation; defaults to server-side today")
    ] = None,
) -> float:
    return await user_repo.remaining_weekly_hours(verified.user_id, date or moscow_today())


@router.get("/users/me/remaining_daily_hours")
async def get_remaining_daily_hours(
    user_repo: UserRepoDep,
    verified: ActorDep,
    date: Annotated[
        dtm.date | None, Query(description="Date for quota calculation; defaults to server-side today")
    ] = None,
) -> float:
    return await user_repo.remaining_daily_hours(verified.user_id, date or moscow_today())


@router.get("/users/user_id")
async def get_user_id(
    user_repo: UserRepoDep,
    verification: BotActorDep,
    telegram_id: int | None = None,
    email: str | None = None,
    alias: str | None = None,
) -> int | None:
    await check_lookup(verification, user_repo, telegram_id=telegram_id, email=email, alias=alias)
    return await user_repo.get_user_id(telegram_id=telegram_id, email=email, alias=alias)


@router.post("/users/sync_telegram_alias")
async def sync_telegram_alias(
    user_repo: UserRepoDep, data: SyncTelegramAliasRequest, verified: BotActorDep
) -> int | None:
    if data.telegram_id != verified.telegram_id:
        raise ForbiddenException()
    verified.auth.audit_target("music-room.sync-alias", {"telegram_id": data.telegram_id})
    return await user_repo.sync_telegram_alias(data.telegram_id, data.username)


@router.get("/users/get_user")
async def get_user(
    user_repo: UserRepoDep,
    verification: BotActorDep,
    telegram_id: int | None = None,
    email: str | None = None,
    alias: str | None = None,
) -> ViewUser:
    await check_lookup(verification, user_repo, telegram_id=telegram_id, email=email, alias=alias)
    user_id = await user_repo.get_user_id(telegram_id=telegram_id, email=email, alias=alias)
    return cast(ViewUser, await user_repo.get_user(user_id=user_id))


@router.post("/users/set_status")
async def set_user_status(
    user_repo: UserRepoDep,
    verified: BotActorDep,
    status: UserStatus,
    telegram_id: int | None = None,
    email: str | None = None,
    alias: str | None = None,
) -> Response:
    await require_role(verified, user_repo, frozenset({UserStatus.ADMIN}))
    user_id = await user_repo.get_user_id(telegram_id=telegram_id, email=email, alias=alias)
    try:
        await user_repo.set_status(user_id=user_id, status=status)
        verified.auth.audit_target("music-room.set-status", {"user_id": cast(int, user_id), "status": status})
        return JSONResponse(content={"status": "success"})
    except NoResultFound:
        return JSONResponse(status_code=404, content={"status": "error, no such user"})


@router.post("/users/is_using_music_room")
async def set_is_using_music_room(
    user_repo: UserRepoDep,
    verification: BotActorDep,
    is_using_music_room: bool,
    telegram_id: int | None = None,
    email: str | None = None,
    alias: str | None = None,
) -> Response:
    own = await user_repo.get_user(verification.user_id)
    if (
        (telegram_id is not None and telegram_id != verification.telegram_id)
        or (email is not None and email != verification.email)
        or (alias is not None and (own is None or alias != own.alias))
    ):
        raise ForbiddenException()
    user_id = await user_repo.get_user_id(telegram_id=telegram_id, email=email, alias=alias)
    if user_id != verification.user_id:
        raise ForbiddenException()
    try:
        await user_repo.set_is_using_music_room(user_id=user_id, value=is_using_music_room)
        verification.auth.audit_target("music-room.set-usage", {"user_id": user_id})
        return JSONResponse(content={"status": "success"})
    except NoResultFound:
        return JSONResponse(status_code=404, content={"status": "error, no such user"})
