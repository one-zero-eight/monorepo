from enum import StrEnum
from functools import cache
from pathlib import Path

from pydantic import Field, SecretStr

from src.common_pydantic import BaseSchema
from src.logging_ import logger


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TESTING = "testing"
    STAGING = "staging"
    PRODUCTION = "production"

    @property
    def is_deployed(self) -> bool:
        return self in (Environment.STAGING, Environment.PRODUCTION)


DEFAULT_GATEWAY = "https://api.innohassle.ru"
DEFAULT_ACCOUNTS_API_URL = f"{DEFAULT_GATEWAY}/accounts/v0"


class AccountsSettings(BaseSchema):
    api_url: str = Field(default=DEFAULT_ACCOUNTS_API_URL, min_length=1)
    "Accounts endpoint for this process."
    api_key: SecretStr | None = None


class ServiceToServiceSettings(BaseSchema):
    api_url: str | None = Field(default=None, min_length=1)
    "Override the gateway URL, for example to run the target service locally."
    local_token: SecretStr | None = None
    "Internal JWT for a local service in development"


class OptionalServiceToServiceSettings(ServiceToServiceSettings):
    enabled: bool = True


class ServiceSettingsBase(BaseSchema):
    """Common application settings for all services."""

    accounts: AccountsSettings = Field(default_factory=AccountsSettings)
    "This service’s own Accounts credential; never shared across services"
    app_root_path: str = ""
    'Prefix for the API path (e.g. "/api/v0")'
    cors_allow_origin_regex: str = ".*"
    """
    Allowed origins for CORS: from which domains requests to the API are allowed.
    Specify as a regex: `https://.*.innohassle.ru`
    """


@cache
def is_running_in_docker() -> bool:  # pragma: no cover
    # Common in many Docker containers
    if Path("/.dockerenv").exists():
        result = True
    else:
        # Works on many Linux hosts/containers
        cgroup_paths = [
            Path("/proc/self/cgroup"),
            Path("/proc/1/cgroup"),
        ]
        markers = ("docker", "containerd", "kubepods", "podman", "lxc")
        result = False
        for path in cgroup_paths:
            try:
                content = path.read_text()
            except OSError:
                continue
            if any(marker in content for marker in markers):
                result = True
                break

    if result:
        logger.info("Running in Docker. Will use docker containers for databases by default")
    else:
        logger.info("Running locally. Will use 127.0.0.1 for databases by default")

    return result


def default_mongo_uri() -> SecretStr:
    in_docker = is_running_in_docker()
    if in_docker:
        return SecretStr(
            "mongodb://onezeroeight:herewethinkbig@mongodb:27017/?authSource=admin&replicaSet=rs0&directConnection=true"
        )
    else:
        return SecretStr(
            "mongodb://onezeroeight:herewethinkbig@127.0.0.1:27017/?authSource=admin&replicaSet=rs0&directConnection=true"
        )


def default_postgres_url(*, database: str) -> SecretStr:
    host = "postgres" if is_running_in_docker() else "127.0.0.1"
    return SecretStr(f"postgresql+psycopg://postgres:postgres@{host}:5432/{database}")


def default_minio_endpoint() -> str:
    in_docker = is_running_in_docker()
    if in_docker:
        return "minio:9000"
    else:
        return "127.0.0.1:9000"


class MongoDatabaseSettings(BaseSchema):
    uri: SecretStr = Field(
        default_factory=default_mongo_uri,
        examples=[
            "mongodb://onezeroeight:herewethinkbig@127.0.0.1:27017/?authSource=admin&replicaSet=rs0&directConnection=true",
            "mongodb://onezeroeight:herewethinkbig@mongodb:27017/?authSource=admin&replicaSet=rs0&directConnection=true",
        ],
    )
    "MongoDB database settings, if you do not specify database name in the uri, it will use the service name (f.e. 'clubs')"


class MinioSettings(BaseSchema):
    endpoint: str = Field(
        default_factory=default_minio_endpoint,
        examples=["127.0.0.1:9000", "minio:9000"],
    )
    "URL of the target service."
    secure: bool = False
    "Use https connection to the service."
    region: str | None = None
    "Region of the service."
    bucket: str = "clubs"
    "Name of the bucket in the service."
    access_key: str = "onezeroeight"
    "Access key (user ID) of a user account in the service."
    secret_key: SecretStr = SecretStr("herewethinkbig")
    "Secret key (password) for the user account."
    club_logos_prefix: str = "logos/"
    club_description_images_prefix: str = "description-images/"
    board_game_photos_prefix: str = "board-game-photos/"
