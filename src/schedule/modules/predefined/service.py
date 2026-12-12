"""Predefined-data update for the preserved parser/admin API."""

from src.schedule.modules.event_groups.repository import SqlEventGroupRepository
from src.schedule.modules.predefined.storage import JsonPredefinedUsers
from src.schedule.modules.predefined.utils import setup_predefined_data_from_object


async def update_predefined(user_storage: JsonPredefinedUsers, groups: SqlEventGroupRepository) -> list[str]:
    setup_predefined_data_from_object(user_storage)
    user_groups = {alias for user in user_storage.users for alias in user.groups}
    existing = {group.alias for group in await groups.read_all()}
    missing_users = user_groups - existing
    missing_academic = {
        group.event_group_alias for group in user_storage.academic_groups if group.event_group_alias
    } - existing
    return list(missing_users) + list(missing_academic)
