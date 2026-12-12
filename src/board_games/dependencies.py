from typing import Annotated

from fastapi import Depends, HTTPException
from starlette import status

from src.auth import Auth, UserDep
from src.board_games.modules.users import users_repo
from src.board_games.mongo import UserRole
from src.logging_ import logger


async def ensure_board_games_admin(auth: UserDep) -> Auth:
    user = await users_repo.read_by_innohassle_id(auth.user.uid)
    if not user or user.role != UserRole.ADMIN:
        logger.warning(
            f"User {auth.user.uid} ({auth.user.email}) is not an admin in board games service, but tried to access admin-only endpoint"
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are not an admin in board games service")
    return auth


BoardGamesAdminDep = Annotated[Auth, Depends(ensure_board_games_admin)]
