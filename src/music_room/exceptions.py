from typing import ClassVar

from fastapi import HTTPException
from pydantic import BaseModel
from starlette import status


class ExceptionWithDetail(BaseModel):
    detail: str


class ForbiddenException(HTTPException):
    """
    HTTP_403_FORBIDDEN
    """

    def __init__(self):
        super().__init__(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=self.responses[403]["description"],
        )

    responses: ClassVar = {403: {"description": "Not enough permissions", "model": ExceptionWithDetail}}


class CollisionInBookings(HTTPException):
    """
    HTTP_409_CONFLICT
    """

    def __init__(self):
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            detail=self.responses[409]["description"],
        )

    responses: ClassVar = {409: {"description": "Overlapping bookings", "model": ExceptionWithDetail}}


class NotEnoughWeeklyHoursToBook(HTTPException):
    """
    HTTP_409_CONFLICT
    """

    def __init__(self):
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            detail=self.responses[409]["description"],
        )

    responses: ClassVar = {409: {"description": "Not enough weekly hours to book", "model": ExceptionWithDetail}}


class NotEnoughDailyHoursToBook(HTTPException):
    """
    HTTP_409_CONFLICT
    """

    def __init__(self):
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            detail=self.responses[409]["description"],
        )

    responses: ClassVar = {409: {"description": "Not enough daily hours to book", "model": ExceptionWithDetail}}


class NotWorkingHours(HTTPException):
    """
    HTTP_403_FORBIDDEN
    """

    def __init__(self):
        super().__init__(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=self.responses[403]["description"],
        )

    responses: ClassVar = {403: {"description": "The Music Room is closed at this time", "model": ExceptionWithDetail}}


class UserExists(HTTPException):
    """
    HTTP_409_CONFLICT
    """

    def __init__(self):
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            detail=self.responses[409]["description"],
        )

    responses: ClassVar = {
        409: {"description": "User with this telegram id already exists", "model": ExceptionWithDetail}
    }


class UserDidNotConnectTelegram(HTTPException):
    """
    HTTP_400_BAD_REQUEST
    """

    def __init__(self):
        super().__init__(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=self.responses[400]["description"],
        )

    responses: ClassVar = {
        400: {"description": "User did not connect telegram in InNoHassle-Accounts", "model": ExceptionWithDetail}
    }


class NoSuchBooking(HTTPException):
    """
    HTTP_404_NOT_FOUND
    """

    def __init__(self):
        super().__init__(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=self.responses[404]["description"],
        )

    responses: ClassVar = {404: {"description": "No such booking", "model": ExceptionWithDetail}}


class IncorrectOffset(HTTPException):
    """
    HTTP_400_BAD_REQUEST
    """

    def __init__(self):
        super().__init__(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=self.responses[400]["description"],
        )

    responses: ClassVar = {400: {"description": "You can book only for the next 7 days", "model": ExceptionWithDetail}}
