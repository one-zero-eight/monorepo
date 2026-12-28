from src.config import root_settings
from src.config_root_schema import require_not_none
from src.printers.config_schema import PrintersSettings

settings: PrintersSettings = require_not_none(
    root_settings.printers_service,
    "Printers settings are not configured, please check your settings file",
)
