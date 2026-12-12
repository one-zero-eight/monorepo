"""Profiles and quotas. ADMIN and LORD can export users; only ADMIN can change status."""

import datetime as dtm
from typing import Annotated, cast

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from pydantic import EmailStr
from sqlalchemy.exc import NoResultFound

from src.common_datetime import moscow_today
from src.music_room.dependencies import (
    S2S,
    UserOrBotDep,
    UserOrBotOrAiDep,
    UserOrBotOrS2SDep,
    UserRepoDep,
    actor_status,
    require_role,
    resolve_actor,
)
from src.music_room.modules.users.schemas import FillUserProfile, SyncTelegramAliasRequest, UserStatus, ViewUser
from src.music_room.modules.users.service import DOCX_MEDIA_TYPE, export_users

router = APIRouter(tags=["Users"], route_class=AutoDeriveResponsesAPIRoute)
ADMIN_ROLES = frozenset({UserStatus.LORD, UserStatus.ADMIN})


@router.get(
    "/users/export",
    responses={200: {"content": {DOCX_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}}}},
    response_class=Response,
)
async def get_list_of_all_users(user_repo: UserRepoDep, auth: UserOrBotOrS2SDep) -> Response:
    if not S2S.matches(auth.claims):
        await require_role(auth, user_repo, ADMIN_ROLES)
    return await export_users(user_repo)


@router.get("/users/")
async def get_all_users(user_repo: UserRepoDep, auth: UserOrBotDep) -> list[ViewUser]:
    await require_role(auth, user_repo, ADMIN_ROLES)
    return await user_repo.get_all_users()


@router.get("/users/me")
async def get_me(user_repo: UserRepoDep, auth: UserOrBotOrAiDep) -> ViewUser:
    return ViewUser.model_validate(await resolve_actor(auth, user_repo))


@router.post("/users/me/fill_profile")
async def fill_profile(user_repo: UserRepoDep, user: FillUserProfile, auth: UserOrBotDep) -> ViewUser:
    actor = await resolve_actor(auth, user_repo)
    return await user_repo.fill_profile(actor.id, user)


@router.get("/users/me/remaining_weekly_hours")
async def get_remaining_weekly_hours(
    user_repo: UserRepoDep,
    auth: UserOrBotOrAiDep,
    date: Annotated[
        dtm.date | None, Query(description="Date for quota calculation; defaults to server-side today")
    ] = None,
) -> float:
    actor = await resolve_actor(auth, user_repo)
    return await user_repo.remaining_weekly_hours(actor.id, date or moscow_today(), actor_status(auth, actor))


@router.get("/users/me/remaining_daily_hours")
async def get_remaining_daily_hours(
    user_repo: UserRepoDep,
    auth: UserOrBotOrAiDep,
    date: Annotated[
        dtm.date | None, Query(description="Date for quota calculation; defaults to server-side today")
    ] = None,
) -> float:
    actor = await resolve_actor(auth, user_repo)
    return await user_repo.remaining_daily_hours(actor.id, date or moscow_today(), actor_status(auth, actor))


@router.get("/users/user_id")
async def get_user_id(
    user_repo: UserRepoDep,
    auth: UserOrBotOrS2SDep,
    telegram_id: int | None = None,
    email: EmailStr | None = None,
    alias: str | None = None,
) -> int | None:
    if S2S.matches(auth.claims):
        if email is None or telegram_id is not None or alias is not None:
            raise HTTPException(422, "Service lookups require an email only")
    else:
        await require_role(auth, user_repo, ADMIN_ROLES)
    return await user_repo.get_user_id(telegram_id=telegram_id, email=email, alias=alias)


@router.post("/users/sync_telegram_alias")
async def sync_telegram_alias(user_repo: UserRepoDep, data: SyncTelegramAliasRequest, auth: UserOrBotDep) -> int | None:
    telegram_id = auth.user.telegram_id
    if telegram_id is None:
        raise HTTPException(403, "Not enough permissions")
    return await user_repo.sync_telegram_alias(telegram_id, data.username)


@router.get("/users/get_user")
async def get_user(
    user_repo: UserRepoDep,
    auth: UserOrBotDep,
    telegram_id: int | None = None,
    email: str | None = None,
    alias: str | None = None,
) -> ViewUser:
    await require_role(auth, user_repo, ADMIN_ROLES)
    user_id = await user_repo.get_user_id(telegram_id=telegram_id, email=email, alias=alias)
    return cast(ViewUser, await user_repo.get_user(user_id=user_id))


@router.post("/users/set_status")
async def set_user_status(
    user_repo: UserRepoDep,
    auth: UserOrBotDep,
    status: UserStatus,
    telegram_id: int | None = None,
    email: str | None = None,
    alias: str | None = None,
) -> Response:
    await require_role(auth, user_repo, frozenset({UserStatus.ADMIN}))
    user_id = await user_repo.get_user_id(telegram_id=telegram_id, email=email, alias=alias)
    try:
        await user_repo.set_status(user_id=user_id, status=status)
        return JSONResponse(content={"status": "success"})
    except NoResultFound:
        return JSONResponse(status_code=404, content={"status": "error, no such user"})


@router.post("/users/is_using_music_room")
async def set_is_using_music_room(
    user_repo: UserRepoDep,
    auth: UserOrBotDep,
    is_using_music_room: bool,
    telegram_id: int | None = None,
    email: str | None = None,
    alias: str | None = None,
) -> Response:
    actor = await resolve_actor(auth, user_repo)
    if (
        (telegram_id is not None and telegram_id != auth.user.telegram_id)
        or (email is not None and email != auth.user.email)
        or (alias is not None and alias != actor.alias)
    ):
        raise HTTPException(403, "Not enough permissions")
    user_id = await user_repo.get_user_id(telegram_id=telegram_id, email=email, alias=alias)
    if user_id != actor.id:
        raise HTTPException(403, "Not enough permissions")
    try:
        await user_repo.set_is_using_music_room(user_id=user_id, value=is_using_music_room)
        return JSONResponse(content={"status": "success"})
    except NoResultFound:
        return JSONResponse(status_code=404, content={"status": "error, no such user"})
