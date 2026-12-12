from typing import Annotated

from fastapi import Depends, Request

from src.auth import Accept, Auth, ServiceJWT, UserDep, UserJWT
from src.when2meet.room_booking import RoomBookings

User = UserJWT()
AiTools = ServiceJWT("when2meet/ai-tools", act_sub="uid")

UserOrAiDep = Annotated[Auth, Depends(Accept(User, AiTools))]


async def get_room_bookings(request: Request, auth: UserDep) -> RoomBookings:
    return RoomBookings(request.app.state.room_booking, auth.user.uid)


RoomBookingsDep = Annotated[RoomBookings, Depends(get_room_bookings)]
