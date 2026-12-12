"""Resolve the user or display room for a booking request."""

from typing import Annotated

from fastapi import Depends, HTTPException

from src.auth import Accept, Auth, ServiceJWT, TvClaims, TvJWT, UserJWT
from src.room_booking.config_schema import Room
from src.room_booking.modules.rooms.repository import room_repository

User = UserJWT()
AiTools = ServiceJWT("room-booking/ai-tools", act_sub="uid")
S2S = ServiceJWT("room-booking/s2s", act_sub="all")

BookForUser = ServiceJWT("room-booking/book-for-user", act_sub="uid")

UserOrAiDep = Annotated[Auth, Depends(Accept(User, AiTools))]
BookingReaderDep = Annotated[Auth, Depends(Accept(User, AiTools, BookForUser, S2S))]
BookingWriterDep = Annotated[Auth, Depends(Accept(User, AiTools, BookForUser))]
BookingEditorDep = Annotated[Auth, Depends(Accept(User, BookForUser))]
S2SDep = Annotated[Auth, Depends(Accept(S2S))]
UserOrTvDep = Annotated[Auth, Depends(Accept(User, TvJWT()))]


def tv_room(auth: Auth) -> Room | None:
    if not isinstance(auth.claims, TvClaims):
        return None
    room = room_repository.get_by_id(auth.claims.room_id)
    if room is None:
        raise HTTPException(401, "Unable to verify credentials")
    return room
