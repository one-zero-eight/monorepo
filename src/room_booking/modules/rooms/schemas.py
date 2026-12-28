from pydantic import BaseModel


class CanBookResponse(BaseModel):
    can_book: bool
    reason_why_cannot: str
