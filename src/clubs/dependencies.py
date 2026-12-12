from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException

from src.auth import Accept, Auth, NoToken, ServiceJWT, UserDep, UserJWT
from src.clubs.modules.users import users_repo
from src.clubs.mongo import Club, UserRole

User = UserJWT()
AiTools = ServiceJWT("clubs/ai-tools", act_sub="uid")
S2S = ServiceJWT("clubs/s2s", act_sub="all")

PublicOrAiDep = Annotated[Auth | None, Depends(Accept(User, AiTools, NoToken()))]
S2SDep = Annotated[Auth, Depends(Accept(S2S))]


@dataclass(frozen=True)
class ClubAccess:
    user_id: str | None
    is_admin: bool

    def can_manage(self, club: Club) -> bool:
        return self.is_admin or (self.user_id is not None and self.user_id == club.leader_innohassle_id)

    def require(self, club: Club | None, detail: str) -> Club:
        if club is None:
            raise HTTPException(404, "Club not found")
        if not self.can_manage(club):
            raise HTTPException(403, detail)
        return club


async def club_access(auth: Auth | None) -> ClubAccess:
    # Only a direct user session can preview changes as a leader or administrator.
    if auth is None or auth.via_ai:
        return ClubAccess(None, False)
    user = await users_repo.read_by_innohassle_id(auth.user.uid)
    return ClubAccess(auth.user.uid, user is not None and user.role == UserRole.ADMIN)


async def ensure_clubs_admin(auth: UserDep) -> Auth:
    if not (await club_access(auth)).is_admin:
        raise HTTPException(403, "You are not an admin in clubs service")
    return auth


ClubsAdminDep = Annotated[Auth, Depends(ensure_clubs_admin)]
