__all__ = ["CreateBooking", "ViewBooking"]

import datetime as dtm

from pydantic import BaseModel, ConfigDict, NaiveDatetime, model_validator


class CreateBooking(BaseModel):
    time_start: NaiveDatetime
    time_end: NaiveDatetime

    @model_validator(mode="after")
    def order_times(self):
        if self.time_start >= self.time_end:
            raise ValueError("`time_start` must be less than `time_end`")
        return self


class ViewBooking(BaseModel):
    id: int
    user_id: int
    user_alias: str
    user_name: str | None = None
    time_start: dtm.datetime
    time_end: dtm.datetime

    model_config = ConfigDict(from_attributes=True)
