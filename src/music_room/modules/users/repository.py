__all__ = ["SqlUserRepository"]

import datetime as dtm

from sqlalchemy import and_, extract, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import NoResultFound
from sqlalchemy.ext.asyncio import AsyncSession

from src.common_datetime import moscow_today
from src.music_room.exceptions import UserExists
from src.music_room.models import Booking, User
from src.music_room.modules.users.schemas import CreateUser, FillUserProfile, UserStatus, ViewUser
from src.music_room.tools import count_duration


class SqlUserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, user: CreateUser) -> ViewUser:
        session = self.session
        query = (
            insert(User).values(**user.model_dump()).on_conflict_do_nothing(index_elements=[User.email]).returning(User)
        )
        obj = await session.scalar(query)
        if obj is None:
            raise UserExists()
        await session.flush()
        return ViewUser.model_validate(obj)

    async def get_user(self, user_id: int | None) -> ViewUser | None:
        session = self.session
        query = select(User).where(User.id == user_id)
        obj = await session.scalar(query)
        if obj:
            return ViewUser.model_validate(obj)
        return None

    async def get_multiple_users(self, user_ids: list[int]) -> list[ViewUser]:
        session = self.session
        query = select(User).where(User.id.in_(user_ids))
        objs = await session.scalars(query)
        return [ViewUser.model_validate(obj) for obj in objs]

    async def get_all_users(self) -> list[ViewUser]:
        session = self.session
        query = select(User)
        objs = await session.scalars(query)
        return [ViewUser.model_validate(obj) for obj in objs]

    async def fill_profile(self, user_id: int, data: FillUserProfile) -> ViewUser:
        session = self.session
        query = update(User).where(User.id == user_id).values(name=data.name, alias=data.alias).returning(User)
        obj = await session.scalar(query)
        await session.flush()
        return ViewUser.model_validate(obj)

    async def get_status(self, user_id: int | None) -> UserStatus:
        session = self.session
        query = select(User.status).where(User.id == user_id)
        status = await session.scalar(query)
        if status is None:
            return UserStatus.FREE
        return UserStatus(status)

    async def set_status(self, user_id: int | None, status: UserStatus) -> None:
        session = self.session
        query = select(User).where(User.id == user_id)
        user = await session.scalar(query)
        if not user:
            raise NoResultFound("No such user")

        user.status = status
        await session.flush()

    async def set_is_using_music_room(self, user_id: int, value: bool) -> None:
        session = self.session
        query = select(User).where(User.id == user_id)
        user = await session.scalar(query)
        if not user:
            raise NoResultFound("No such user")

        user.is_using_music_room = value
        await session.flush()

    async def sync_telegram_alias(self, telegram_id: int, username: str) -> int | None:
        session = self.session
        query = select(User).where(User.telegram_id == telegram_id)
        user = await session.scalar(query)

        if user is None:
            return None

        user_id = user.id
        if user.alias != username:
            user.alias = username
            await session.flush()

        return user_id

    async def remaining_weekly_hours(self, user_id: int | None, date: dtm.date | None = None) -> float:
        session = self.session
        if date is None:
            date = moscow_today()
        start_of_week = date - dtm.timedelta(days=date.weekday())
        end_of_week = start_of_week + dtm.timedelta(days=7)
        query = select(Booking).where(
            Booking.user_id == user_id,
            Booking.time_start >= start_of_week,
            Booking.time_start < end_of_week,
        )
        objs = await session.scalars(query)
        spent_hours = 0.0
        for obj in objs:
            spent_hours += float(count_duration(obj.time_start, obj.time_end))
        status = await self.get_status(user_id)
        return status.max_hours_to_book_per_week() - spent_hours

    async def remaining_daily_hours(self, user_id: int | None, date: dtm.date) -> float:
        session = self.session
        query = select(Booking).where(
            and_(
                Booking.user_id == user_id,
                extract("day", Booking.time_start) == date.day,
                extract("year", Booking.time_start) == date.year,
                extract("month", Booking.time_start) == date.month,
            )
        )
        objs = await session.scalars(query)
        spent_hours = 0.0
        for obj in objs:
            spent_hours += float(count_duration(obj.time_start, obj.time_end))
        status = await self.get_status(user_id)
        return status.max_hours_to_book_per_day() - spent_hours

    async def get_user_id(
        self, telegram_id: int | None = None, email: str | None = None, alias: str | None = None
    ) -> int | None:
        session = self.session
        if telegram_id is None and email is None and alias is None:
            return None
        clauses = []
        if email is not None:
            clauses.append(User.email == email)
        if telegram_id is not None:
            clauses.append(User.telegram_id == telegram_id)
        if alias is not None:
            clauses.append(User.alias == alias)
        query = select(User.id).where(or_(*clauses))
        return await session.scalar(query)
