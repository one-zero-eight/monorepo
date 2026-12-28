from pydantic import BaseModel, ConfigDict, Field

from src.clients.schedule_assistant import ScheduleAssistantClient as GeneratedScheduleAssistantClient
from src.clients.schedule_assistant.exceptions import ApiError
from src.clients.schedule_assistant.models import BatchAliasesIcsRequest
from src.common_fastapi import IntegrationDisabled
from src.schedule.exceptions import EventGroupNotFoundException


class AssistantEventGroup(BaseModel):
    model_config = ConfigDict(extra="ignore")

    alias: str
    name: str
    description: str | None = None
    tags: list[dict] = Field(default_factory=list)


class ScheduleAssistantClient:
    def __init__(self, api: GeneratedScheduleAssistantClient | None) -> None:
        self.api = api

    async def get_event_groups(self) -> list[AssistantEventGroup]:
        if self.api is None:
            return []
        response = await self.api.schedule_integration_list_event_groups()
        return [AssistantEventGroup.model_validate(group.model_dump()) for group in response.event_groups]

    async def get_user_predefined(self, email: str) -> list[str]:
        if self.api is None:
            return []
        response = await self.api.schedule_integration_get_predefined_aliases(email)
        return response.event_groups

    async def get_event_group_ics(self, alias: str) -> bytes:
        if self.api is None:
            raise IntegrationDisabled("Schedule Assistant")
        try:
            response = await self.api.schedule_integration_get_event_group_ics(alias)
        except ApiError as error:
            if error.status_code == 404:
                raise EventGroupNotFoundException() from error
            raise
        return response.encode("utf-8")

    async def get_event_groups_ics(self, aliases: list[str]) -> bytes:
        if self.api is None:
            raise IntegrationDisabled("Schedule Assistant")
        response = await self.api.schedule_integration_get_event_groups_ics(BatchAliasesIcsRequest(aliases=aliases))
        return response.encode("utf-8")
