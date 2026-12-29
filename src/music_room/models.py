__all__ = ["Base", "Booking", "User"]

import datetime as dtm

from sqlalchemy import BigInteger, DateTime, ForeignKey
from sqlalchemy.ext.associationproxy import AssociationProxy, association_proxy
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase): ...


class User(Base):
    __tablename__ = "user"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str | None] = mapped_column(nullable=True)
    alias: Mapped[str | None] = mapped_column(nullable=True)
    email: Mapped[str] = mapped_column(unique=True, nullable=False)
    status: Mapped[str] = mapped_column(nullable=False, default="free")
    telegram_id: Mapped[int] = mapped_column(BigInteger(), nullable=True, default="null")
    is_using_music_room: Mapped[bool] = mapped_column(nullable=False, default=True)
    booking: Mapped[list[Booking]] = relationship(back_populates="user")


class Booking(Base):
    __tablename__ = "booking"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    user: Mapped[User] = relationship(back_populates="booking", lazy="joined")
    user_alias: AssociationProxy[str] = association_proxy("user", "alias")
    user_name: AssociationProxy[str | None] = association_proxy("user", "name")
    time_start: Mapped[dtm.datetime] = mapped_column(DateTime)
    time_end: Mapped[dtm.datetime] = mapped_column(DateTime)
