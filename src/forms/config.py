from src.config import root_settings
from src.config_root_schema import require_not_none
from src.forms.config_schema import FormsSettings

settings: FormsSettings = require_not_none(
    root_settings.forms_service,
    "Forms service settings are not configured, please check your settings file",
)
