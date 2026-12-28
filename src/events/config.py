from src.config import root_settings
from src.config_root_schema import require_not_none
from src.events.config_schema import EventsSettings

settings: EventsSettings = require_not_none(
    root_settings.events_service,
    "Events service settings are not configured, please check your settings file",
)
