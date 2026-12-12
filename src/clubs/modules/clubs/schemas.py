"""HTTP projections, distinct from persisted Beanie Club documents."""

from beanie import PydanticObjectId
from pydantic import Field

from src.clubs.mongo import ClubType, LinkSchema, PendingClubUpdate
from src.common_pydantic import BaseSchema


class PublicClub(BaseSchema):
    id: PydanticObjectId
    is_active: bool = True
    slug: str
    title: str
    short_description: str
    description: str
    logo_file_id: str | None = None
    type: ClubType
    leader_innohassle_id: str | None = None
    links: list[LinkSchema] = Field(default_factory=list)
    sport_id: str | None = None


class ClubView(PublicClub):
    pending_update: PendingClubUpdate | None = None
    "Visible only to the actual user leader/admin, never to an AI profile."


class OwnedClub(BaseSchema):
    club_id: str
    title: str
