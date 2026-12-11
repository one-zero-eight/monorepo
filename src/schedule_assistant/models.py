import datetime as dtm
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, LargeBinary, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def _term_fk() -> Mapped[str]:
    return mapped_column(
        String, ForeignKey("term.id", ondelete="CASCADE", onupdate="CASCADE"), primary_key=True, nullable=False
    )


class TermRow(Base):
    """One academic term (semester) with its own copy of every schedule resource."""

    __tablename__ = "term"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    name: Mapped[str] = mapped_column(String, nullable=False)
    periods: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    main_period: Mapped[str] = mapped_column(String, nullable=False)
    time_grids: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    main_time_grid: Mapped[str] = mapped_column(String, nullable=False)
    starting_day: Mapped[str] = mapped_column(String, nullable=False)
    sections: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    instructor_positions: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    course_instructor_roles: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    course_component_tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    room_attributes: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)


class StudentGroupRow(Base):
    __tablename__ = "student_groups"

    term_id: Mapped[str] = _term_fk()
    code: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str | None] = mapped_column(String, nullable=True)
    estimated_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    students: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)


class CourseRow(Base):
    __tablename__ = "courses"

    term_id: Mapped[str] = _term_fk()
    name: Mapped[str] = mapped_column(String, primary_key=True)
    color: Mapped[str | None] = mapped_column(String(7), nullable=True)
    section_code: Mapped[str] = mapped_column(String, nullable=False)
    short_name: Mapped[str | None] = mapped_column(String, nullable=True)
    name_ru: Mapped[str | None] = mapped_column(String, nullable=True)
    short_name_ru: Mapped[str | None] = mapped_column(String, nullable=True)
    notes: Mapped[str] = mapped_column(String, nullable=False, default="")
    moodle_url: Mapped[str | None] = mapped_column(String, nullable=True)
    instructors: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    components: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)


class InstructorRow(Base):
    __tablename__ = "instructors"

    term_id: Mapped[str] = _term_fk()
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name_en: Mapped[str | None] = mapped_column(String, nullable=True)
    name_ru: Mapped[str | None] = mapped_column(String, nullable=True)
    email: Mapped[str | None] = mapped_column(String, nullable=True)
    alias: Mapped[str | None] = mapped_column(String, nullable=True)
    position: Mapped[str | None] = mapped_column(String, nullable=True)
    slot_preferences: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)


class RoomRow(Base):
    __tablename__ = "rooms"

    term_id: Mapped[str] = _term_fk()
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    capacity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    features: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)


class PreferenceInviteLinkRow(Base):
    __tablename__ = "preference_invite_links"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    term_id: Mapped[str] = mapped_column(
        String, ForeignKey("term.id", ondelete="CASCADE", onupdate="CASCADE"), nullable=False, index=True
    )
    instructor_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    expires_at: Mapped[dtm.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[dtm.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[str] = mapped_column(String, nullable=False)


class DistributionUploadRow(Base):
    __tablename__ = "distribution_uploads"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    term_id: Mapped[str] = mapped_column(
        String, ForeignKey("term.id", ondelete="CASCADE", onupdate="CASCADE"), nullable=False, index=True
    )
    section_code: Mapped[str] = mapped_column(String, nullable=False, index=True)
    filename: Mapped[str] = mapped_column(String, nullable=False)
    content_type: Mapped[str] = mapped_column(String, nullable=False)
    file_bytes: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    uploaded_by: Mapped[str] = mapped_column(String, nullable=False)
    uploaded_at: Mapped[dtm.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sheet_name: Mapped[str | None] = mapped_column(String, nullable=True)
    email_column: Mapped[str | None] = mapped_column(String, nullable=True)
    membership_columns: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    mapping: Mapped[dict[str, str | None]] = mapped_column(JSON, nullable=False, default=dict)
    stats: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    updated_groups: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    skipped_labels: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class BookingJobRow(Base):
    """A booking or cancellation job of the operator: its state and every booking in it."""

    __tablename__ = "booking_jobs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, index=True)
    stop_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    error: Mapped[str | None] = mapped_column(String, nullable=True)
    paused_until: Mapped[dtm.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[dtm.datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    updated_at: Mapped[dtm.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[dtm.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
