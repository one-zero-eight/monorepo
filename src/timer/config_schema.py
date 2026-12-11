from pydantic import Field, SecretStr

from src.common_config import ServiceSettingsBase, default_postgres_url


class TimerSettings(ServiceSettingsBase):
    db_url: SecretStr = Field(
        default_factory=lambda: default_postgres_url(database="timer"),
        examples=[
            "postgresql+psycopg://postgres:postgres@127.0.0.1:5432/timer",
            "postgresql+psycopg://postgres:postgres@postgres:5432/timer",
        ],
    )
    "PostgreSQL database connection URL"
