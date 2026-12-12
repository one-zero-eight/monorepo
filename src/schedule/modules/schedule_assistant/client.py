from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from src.clients.schedule_assistant import ScheduleAssistantClient as GeneratedScheduleAssistantClient
from src.clients.schedule_assistant.exceptions import ApiError
from src.clients.schedule_assistant.models import BatchAliasesIcsRequest
from src.schedule.exceptions import EventGroupNotFoundException


class AssistantEventGroup(BaseModel):
    model_config = ConfigDict(extra="ignore")

    alias: str
    name: str
    description: str | None = None
    tags: list[dict] = Field(default_factory=list)


class ScheduleAssistantClient:
    def __init__(self, api: GeneratedScheduleAssistantClient, *, enabled: bool) -> None:
        self.api = api
        self.enabled = enabled

    async def get_event_groups(self) -> list[AssistantEventGroup]:
        if not self.enabled:
            return []
        response = await self.api.schedule_integration_list_event_groups()
        return [AssistantEventGroup.model_validate(group.model_dump()) for group in response.event_groups]

    async def get_user_predefined(self, email: str) -> list[str]:
        if not self.enabled:
            return []
        response = await self.api.schedule_integration_get_predefined_aliases(email)
        return response.event_groups

    async def get_event_group_ics(self, alias: str) -> bytes:
        if not self.enabled:
            raise EventGroupNotFoundException()
        try:
            response = await self.api.schedule_integration_get_event_group_ics(alias)
        except ApiError as error:
            if error.status_code == 404:
                raise EventGroupNotFoundException() from error
            raise
        return response.encode("utf-8")

    async def get_event_groups_ics(self, aliases: list[str]) -> bytes:
        if not self.enabled:
            raise HTTPException(502, "Schedule Assistant integration is not configured")
        response = await self.api.schedule_integration_get_event_groups_ics(BatchAliasesIcsRequest(aliases=aliases))
        return response.encode("utf-8")
