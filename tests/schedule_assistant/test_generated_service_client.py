"""Generated Assistant AI DTOs remain typed and match the actual receiving policy."""

import datetime as dtm

import httpx
import pytest

from src.clients.schedule_assistant import ScheduleAssistantClient
from src.schedule_assistant.modules.schedule_config.schemas import SectionsConfig
from tests.schedule_assistant.terms import TERM_ID
from tests.schedule_assistant.test_public_timetable import seed_timetable


@pytest.mark.asyncio
async def test_generated_ai_timetable_and_own_groups_contract(
    fastapi_app, schedule_data_repo, inh_accounts_key_set, make_service_token
):
    stored = seed_timetable(schedule_data_repo)
    stored.students_groups[0].students = ["guard-author@innopolis.university"]
    schedule_data_repo.set_sections(
        SectionsConfig(sections=stored.term.sections, students_groups=stored.students_groups)
    )
    token = make_service_token("schedule-assistant/ai-tools", actor="507f1f77bcf86cd799439011")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fastapi_app)) as http:
        client = ScheduleAssistantClient(http, "http://test", headers={"Authorization": "Bearer " + token})
        timetable = await client.public_timetable_get_timetable(TERM_ID)
        assert timetable.term.name == stored.term.name
        assert isinstance(timetable.term.periods[0].start_date, dtm.date)
        assert timetable.courses[0].name == "Algorithms"
        assert "slot_preferences" not in timetable.model_dump_json()
        assert await client.users_get_my_student_groups(TERM_ID) == ["G1"]
