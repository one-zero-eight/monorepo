__all__ = ["CreateUser", "FillUserProfile", "UserStatus", "ViewUser"]

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class UserStatus(StrEnum):
    BANNED = "banned"
    FREE = "free"
    MIDDLE = "middle"
    SENIOR = "senior"
    LORD = "lord"
    ADMIN = "admin"

    def max_hours_to_book_per_day(self) -> int:
        match self:
            case UserStatus.BANNED:
                return 0
            case UserStatus.FREE:
                return 2
            case UserStatus.MIDDLE:
                return 3
            case UserStatus.SENIOR:
                return 4
            case UserStatus.LORD | UserStatus.ADMIN:
                return 15

    def max_hours_to_book_per_week(self) -> int:
        match self:
            case UserStatus.BANNED:
                return 0
            case UserStatus.FREE:
                return 4
            case UserStatus.MIDDLE:
                return 8
            case UserStatus.SENIOR:
                return 10
            case UserStatus.LORD | UserStatus.ADMIN:
                return 150


class CreateUser(BaseModel):
    name: str | None = None
    alias: str | None = None
    email: str
    telegram_id: int
    status: UserStatus = UserStatus.FREE


class FillUserProfile(BaseModel):
    name: str


class ViewUser(BaseModel):
    id: int
    name: str | None = None
    alias: str | None = None
    email: str
    telegram_id: int | None
    status: UserStatus
    is_using_music_room: bool

    model_config = ConfigDict(from_attributes=True)
