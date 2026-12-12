__all__ = ["SqlUserRepository"]

import secrets
import string

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.auth import UserClaims
from src.schedule.models import (
    LinkedCalendar,
    User,
    UserScheduleKeys,
    UserXFavoriteEventGroup,
    UserXHiddenEventGroup,
)
from src.schedule.modules.users.linked import LinkedCalendarCreate, LinkedCalendarUpdate, LinkedCalendarView
from src.schedule.modules.users.schemas import CreateUser, TargetForExport, ViewUser, ViewUserScheduleKey

_get_options = (
    selectinload(User.favorites_association),
    selectinload(User.linked_calendars),
    selectinload(User.hidden_event_groups_association),
)


def select_user_by_id(id_: int):
    return select(User).where(User.id == id_).options(*_get_options).execution_options(populate_existing=True)


MIN_USER_ID = 100_000
MAX_USER_ID = 999_999


async def _get_available_user_ids(session: AsyncSession, count: int = 1) -> list[int] | int:
    q = select(User.id)
    excluded_ids = set(await session.scalars(q))
    excluded_ids: set[int]
    available_ids = set()
    while len(available_ids) < count:
        chosen_id = secrets.randbelow(MAX_USER_ID - MIN_USER_ID + 1) + MIN_USER_ID
        if chosen_id not in excluded_ids:
            available_ids.add(chosen_id)
    return list(available_ids) if count > 1 else available_ids.pop()


def _generate_random_user_schedule_key() -> str:
    return "".join(secrets.choice(string.ascii_letters) for _ in range(6))


class SqlUserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, user: CreateUser) -> ViewUser:
        session = self.session
        available_id = await _get_available_user_ids(session)
        user.id = available_id if isinstance(available_id, int) else available_id[0]
        q = insert(User).values(**user.model_dump()).returning(User).options(*_get_options)
        created = await session.scalar(q)
        return ViewUser.model_validate(created)

    async def read(self, user_id: int) -> ViewUser | None:
        session = self.session
        user = await session.scalar(select_user_by_id(user_id))
        return ViewUser.model_validate(user) if user is not None else None

    async def read_all(self) -> list[ViewUser]:
        session = self.session
        users = await session.scalars(select(User).options(*_get_options))
        return [ViewUser.model_validate(user) for user in users]

    async def read_mapping_by_emails(self, emails: list[str]) -> dict[str, int | None]:
        session = self.session
        q = select(User.email, User.id).where(User.email.in_(emails))
        mapping = (await session.execute(q)).all()
        result = dict.fromkeys(emails)
        for email, user_id in mapping:
            result[email] = user_id
        return result

    async def fetch_user_id_or_create(self, actor: UserClaims) -> int | None:
        query = select(User).where(or_(User.innohassle_id == actor.uid, User.email == actor.email))
        matches = (await self.session.scalars(query)).all()
        if not matches:
            created = await self.create(CreateUser(email=actor.email, name=actor.name, innohassle_id=actor.uid))
            return created.id

        # Never move calendar credentials between Accounts identities on an email collision.
        if len(matches) != 1:
            return None
        user = matches[0]
        if user.innohassle_id is None:
            link = (
                update(User)
                .where(User.id == user.id, User.innohassle_id.is_(None))
                .values(innohassle_id=actor.uid)
                .returning(User.id)
            )
            return await self.session.scalar(link)
        if user.innohassle_id != actor.uid:
            return None
        if user.email != actor.email:
            user.email = actor.email
            await self.session.flush()
        return user.id

    async def add_favorite(self, user_id: int, group_alias: str) -> ViewUser:
        session = self.session
        q = (
            insert(UserXFavoriteEventGroup)
            .values(
                user_id=user_id,
                group_alias=group_alias,
            )
            .on_conflict_do_nothing(
                index_elements=[UserXFavoriteEventGroup.user_id, UserXFavoriteEventGroup.group_alias]
            )
        )
        await session.execute(q)
        user = await session.scalar(select_user_by_id(user_id))
        return ViewUser.model_validate(user)

    async def remove_favorite(self, user_id: int, group_alias: str) -> ViewUser:
        session = self.session
        q = (
            delete(UserXFavoriteEventGroup)
            .where(
                UserXFavoriteEventGroup.user_id == user_id,
            )
            .where(
                UserXFavoriteEventGroup.group_alias == group_alias,
            )
        )
        await session.execute(q)
        user = await session.scalar(select_user_by_id(user_id))
        return ViewUser.model_validate(user)

    async def set_hidden_event_group(self, user_id: int, group_alias: str, hide: bool = True) -> ViewUser:
        session = self.session
        if hide:
            q = (
                insert(UserXHiddenEventGroup)
                .values(
                    user_id=user_id,
                    group_alias=group_alias,
                )
                .on_conflict_do_nothing(
                    index_elements=[UserXHiddenEventGroup.user_id, UserXHiddenEventGroup.group_alias]
                )
            )
        else:
            q = delete(UserXHiddenEventGroup).where(
                UserXHiddenEventGroup.user_id == user_id,
                UserXHiddenEventGroup.group_alias == group_alias,
            )
        await session.execute(q)
        user = await session.scalar(select_user_by_id(user_id))
        return ViewUser.model_validate(user)

    async def set_hidden(self, user_id: int, target: TargetForExport, hide: bool = True):
        session = self.session
        q = (
            update(User)
            .where(User.id == user_id)
            .values(
                {
                    "music_room_hidden": hide if target == TargetForExport.MUSIC_ROOM else User.music_room_hidden,
                    "sports_hidden": hide if target == TargetForExport.SPORT else User.sports_hidden,
                    "moodle_hidden": hide if target == TargetForExport.MOODLE else User.moodle_hidden,
                    "events_hidden": hide if target == TargetForExport.EVENTS else User.events_hidden,
                    "room_bookings_hidden": hide
                    if target == TargetForExport.ROOM_BOOKINGS
                    else User.room_bookings_hidden,
                    "ai_calendar_hidden": hide if target == TargetForExport.AI_CALENDAR else User.ai_calendar_hidden,
                }
            )
            .returning(User)
            .options(*_get_options)
        )
        user = await session.scalar(q)
        return ViewUser.model_validate(user)

    async def link_calendar(self, user_id: int, linked_calendar: LinkedCalendarCreate) -> LinkedCalendarView:
        session = self.session
        q = (
            insert(LinkedCalendar)
            .values(
                user_id=user_id,
                **linked_calendar.model_dump(),
            )
            .returning(LinkedCalendar)
        )

        created_calendar = await session.scalar(q)
        return LinkedCalendarView.model_validate(created_calendar)

    async def set_linked_calendar_hidden(self, user_id: int, alias: str, hide: bool = True) -> ViewUser:
        session = self.session
        q = (
            update(LinkedCalendar)
            .where(
                LinkedCalendar.user_id == user_id,
                LinkedCalendar.alias == alias,
            )
            .values(is_active=not hide)
        )
        await session.execute(q)

        user = await session.scalar(select_user_by_id(user_id))
        return ViewUser.model_validate(user)

    async def delete_linked_calendar(self, user_id: int, alias: str) -> ViewUser:
        session = self.session
        q = delete(LinkedCalendar).where(
            LinkedCalendar.user_id == user_id,
            LinkedCalendar.alias == alias,
        )
        await session.execute(q)

        user = await session.scalar(select_user_by_id(user_id))
        return ViewUser.model_validate(user)

    async def update_linked_calendar(
        self, user_id: int, alias: str, linked_calendar: LinkedCalendarUpdate
    ) -> LinkedCalendarView | None:
        session = self.session
        values = linked_calendar.model_dump(exclude_unset=True)
        if not values:
            q = select(LinkedCalendar).where(
                LinkedCalendar.user_id == user_id,
                LinkedCalendar.alias == alias,
            )
            calendar = await session.scalar(q)
            return LinkedCalendarView.model_validate(calendar) if calendar else None

        q = (
            update(LinkedCalendar)
            .where(
                LinkedCalendar.user_id == user_id,
                LinkedCalendar.alias == alias,
            )
            .values(**values)
            .returning(LinkedCalendar)
        )
        calendar = await session.scalar(q)
        return LinkedCalendarView.model_validate(calendar) if calendar else None

    async def generate_user_schedule_key(self, user_id: int, resource_path: str) -> ViewUserScheduleKey:
        session = self.session
        key = _generate_random_user_schedule_key()
        q = insert(UserScheduleKeys).values(
            user_id=user_id,
            access_key=key,
            resource_path=resource_path,
        )
        await session.execute(q)
        return ViewUserScheduleKey(access_key=key, resource_path=resource_path, user_id=user_id)

    async def get_user_schedule_keys(self, user_id: int) -> list[ViewUserScheduleKey]:
        session = self.session
        q = select(UserScheduleKeys).where(UserScheduleKeys.user_id == user_id)
        keys = await session.scalars(q)
        return [ViewUserScheduleKey.model_validate(key, from_attributes=True) for key in keys]

    async def get_user_schedule_key_for_resource(self, user_id: int, resource_path: str) -> ViewUserScheduleKey | None:
        session = self.session
        q = select(UserScheduleKeys).where(
            UserScheduleKeys.user_id == user_id,
            UserScheduleKeys.resource_path == resource_path,
        )
        key = await session.scalar(q)
        return ViewUserScheduleKey.model_validate(key, from_attributes=True) if key else None

    async def check_user_schedule_key(self, user_id: int, key: str, resource_path: str) -> bool:
        session = self.session
        q = select(UserScheduleKeys).where(
            UserScheduleKeys.user_id == user_id,
            UserScheduleKeys.access_key == key,
            UserScheduleKeys.resource_path == resource_path,
        )
        keyring = await session.scalar(q)
        return keyring is not None

    async def delete_user_schedule_key(self, user_id: int, key: str, resource_path: str) -> None:
        session = self.session
        q = delete(UserScheduleKeys).where(
            UserScheduleKeys.user_id == user_id,
            UserScheduleKeys.access_key == key,
            UserScheduleKeys.resource_path == resource_path,
        )
        await session.execute(q)

    async def get_moodle_credentials(self, user_id: int) -> tuple[int, str] | None:
        query = select(User.moodle_userid, User.moodle_calendar_authtoken).where(User.id == user_id)
        row = (await self.session.execute(query)).one_or_none()
        if row is None or row.moodle_userid is None or row.moodle_calendar_authtoken is None:
            return None
        return row.moodle_userid, row.moodle_calendar_authtoken

    async def set_user_moodle_data(self, user_id: int, moodle_userid: int, moodle_calendar_authtoken: str) -> None:
        session = self.session
        q = (
            update(User)
            .where(User.id == user_id)
            .values(
                {
                    "moodle_userid": moodle_userid,
                    "moodle_calendar_authtoken": moodle_calendar_authtoken,
                }
            )
        )
        await session.execute(q)
