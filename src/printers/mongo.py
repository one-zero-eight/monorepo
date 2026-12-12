__all__ = ["User", "UserRole", "document_models"]

from enum import StrEnum
from typing import ClassVar

from beanie import Document
from pymongo import IndexModel

from src.common_beanie import BeanieDocumentMixin, BeanieSettings
from src.printers.schema_base import BaseSchema


class UserRole(StrEnum):
    DEFAULT = "default"
    ADMIN = "admin"


class UserSchema(BaseSchema):
    innohassle_id: str
    role: UserRole = UserRole.DEFAULT


class User(UserSchema, BeanieDocumentMixin, Document):
    class Settings(BeanieSettings):
        name = "User"
        indexes: ClassVar = [
            IndexModel("innohassle_id", unique=True),
        ]


document_models: list[type[Document]] = [User]
