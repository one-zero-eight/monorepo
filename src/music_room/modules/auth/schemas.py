__all__ = ["SucceedVerificationResult", "VerificationResultWithUserId", "VerificationSource"]

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel


class VerificationSource(StrEnum):
    BOT = "bot"
    API = "api"
    USER = "user"


class SucceedVerificationResult(BaseModel):
    success: Literal[True] = True
    user_id: int | None = None
    telegram_id: int | None = None
    innohassle_id: str | None = None
    email: str | None = None
    source: VerificationSource


class VerificationResultWithUserId(BaseModel):
    success: Literal[True] = True
    user_id: int
    telegram_id: int | None = None
    innohassle_id: str | None = None
    email: str | None = None
    source: VerificationSource
