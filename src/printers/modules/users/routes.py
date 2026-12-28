"""Resolve the current InNoHassle Accounts user for Printers requests."""

from fastapi import APIRouter
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute

from src.printers.dependencies import UserOrBotDep

router = APIRouter(prefix="/users", tags=["User"], route_class=AutoDeriveResponsesAPIRoute)


@router.get("/my_id", responses={401: {"description": "Unable to verify credentials OR Credentials not provided"}})
def get_current_user_id(auth: UserOrBotDep) -> str:
    return auth.user.uid
