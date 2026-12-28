from src.config import root_settings
from src.config_root_schema import require_not_none
from src.schedule.config_schema import ScheduleSettings

settings: ScheduleSettings = require_not_none(
    root_settings.schedule_service,
    "Schedule service settings are not configured, please check your settings file",
)
