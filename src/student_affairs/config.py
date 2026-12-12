from src.config import root_settings
from src.config_root_schema import require_not_none
from src.student_affairs.config_schema import StudentAffairsSettings

settings: StudentAffairsSettings = require_not_none(
    root_settings.student_affairs_service,
    "Student affairs service settings are not configured, please check your settings file",
)
