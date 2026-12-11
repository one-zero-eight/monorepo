import datetime as dtm

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.schedule_assistant.models import TermRow
from src.schedule_assistant.modules.schedule_config.repository import ScheduleConfigRepository
from src.schedule_assistant.modules.schedule_config.schemas import (
    DEFAULT_TEACHING_DAYS,
    DEFAULT_TIME_SLOTS,
    ScheduleConfigUpdate,
    SectionConfig,
    TermConfig,
    TermPartialUpdate,
    TermPeriod,
    TermTimeGrid,
)
from src.schedule_assistant.modules.schedule_config.semester_windows import union_semester_window
from src.schedule_assistant.modules.terms.schemas import (
    VISIBLE_TERM_STATUSES,
    TermCreate,
    TermStatus,
    TermSummary,
)

MAIN_ID = "main"
"Id of the main period and time grid of a new term"


def _copied_sections(sections: list[SectionConfig]) -> list[SectionConfig]:
    """Sections without program periods: period dates belong to the source term."""
    return [
        section.model_copy(
            update={"programs": [program.model_copy(update={"period": None}) for program in section.programs]}
        )
        for section in sections
    ]


class TermRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def _summary(self, row: TermRow) -> TermSummary:
        term = ScheduleConfigRepository(self.session, row.id).get_term()
        assert term is not None
        return TermSummary(
            id=row.id,
            name=term.name,
            status=TermStatus(row.status),
            semester=term.semester,
            teaching_window=union_semester_window(term),
        )

    def _row(self, term_id: str) -> TermRow:
        row = self.session.get(TermRow, term_id)
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Term not found: {term_id!r}")
        return row

    def list_terms(self, *, include_hidden: bool) -> list[TermSummary]:
        """Terms ordered by the start of their main period, then id."""
        query = select(TermRow)
        if not include_hidden:
            query = query.where(TermRow.status.in_(VISIBLE_TERM_STATUSES))
        summaries = [self._summary(row) for row in self.session.scalars(query).all()]
        return sorted(summaries, key=lambda summary: (summary.semester.start_date, summary.id))

    def visible_term_ids(self, *, running_on: dtm.date | None = None) -> list[str]:
        """Ids of terms everyone sees, ordered by start date; with `running_on`, only terms not ended by that day."""
        terms = self.list_terms(include_hidden=False)
        if running_on is not None:
            terms = [term for term in terms if term.teaching_window.end_date >= running_on]
        return [term.id for term in terms]

    def get(self, term_id: str) -> TermSummary:
        return self._summary(self._row(term_id))

    def create(self, request: TermCreate) -> TermSummary:
        if self.session.get(TermRow, request.id) is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"Term already exists: {request.id!r}")
        config_repo = ScheduleConfigRepository(self.session, request.id)
        main_period = TermPeriod(
            id=MAIN_ID,
            name="Main",
            name_ru="Основной",
            start_date=request.semester.start_date,
            end_date=request.semester.end_date,
        )
        if request.copy_from is None:
            main_time_grid = TermTimeGrid(
                id=MAIN_ID, name="Main", name_ru="Основная", days=DEFAULT_TEACHING_DAYS, time_slots=DEFAULT_TIME_SLOTS
            )
            config_repo.set_term(
                TermConfig(
                    name=request.name,
                    periods=[main_period],
                    main_period=main_period.id,
                    time_grids=[main_time_grid],
                    main_time_grid=main_time_grid.id,
                )
            )
        else:
            self._row(request.copy_from)
            source = ScheduleConfigRepository(self.session, request.copy_from).get_assembled()
            term = source.term.model_copy(
                update={
                    "name": request.name,
                    "periods": [main_period],
                    "main_period": main_period.id,
                    "sections": _copied_sections(source.term.sections),
                }
            )
            config_repo.set_config(
                ScheduleConfigUpdate(
                    term=TermPartialUpdate.model_validate(term.model_dump()),
                    rooms=source.rooms,
                    instructors=source.instructors,
                    students_groups=source.students_groups,
                )
            )
        row = self._row(request.id)
        row.status = request.status
        row.revision = 0
        self.session.flush()
        return self._summary(row)

    def set_status(self, term_id: str, new_status: TermStatus) -> TermSummary:
        row = self._row(term_id)
        row.status = new_status
        self.session.flush()
        return self._summary(row)

    def delete(self, term_id: str) -> None:
        self.session.delete(self._row(term_id))
        self.session.flush()
