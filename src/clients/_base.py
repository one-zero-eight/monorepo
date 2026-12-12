"""Shared error contract for generated clients; no imports of individual services."""

from typing import ClassVar


class ClientError(Exception):
    service: ClassVar[str]
    status_code: int | None = None
