"""Personal schedules from Sport v3, using a Sport token issued by Accounts."""

import datetime as dtm

import httpx

from src.clients.sport_v3 import SportV3Client
from src.clients.sport_v3.models import TrainingInfoPersonalSchema


class SportScheduleClient:
    def __init__(self, http: httpx.AsyncClient, base_url: str, *, token: str, timeout: float = 60) -> None:
        self._sdk = SportV3Client(http, base_url, credentials={"Bearer": token}, timeout=timeout)

    async def get_personal_schedule(
        self, *, start: dtm.datetime, end: dtm.datetime
    ) -> list[TrainingInfoPersonalSchema]:
        return await self._sdk.trainings_schedule_get_personal_schedule(start=start, end=end)
