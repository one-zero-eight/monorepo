from src.config import root_settings
from src.config_root_schema import require_not_none
from src.schedule_assistant.config_schema import ScheduleAssistantSettings

settings: ScheduleAssistantSettings = require_not_none(
    root_settings.schedule_assistant_service,
    "Schedule Assistant service settings are not configured, please check your settings file",
)
