"""Authorize booking reminders sent by the Music Room service."""

from typing import Annotated

from fastapi import Depends

from src.auth import Accept, Auth, ServiceJWT

S2S = ServiceJWT("music-room-bot/s2s", act_sub="all")

S2SDep = Annotated[Auth, Depends(Accept(S2S))]
