"""
Terms (semesters). Every term keeps its own copy of settings, sections, student groups, courses, rooms and
instructors, and its own config revision; checks and bookings look only inside one term.

Term-scoped endpoints live under `/terms/{term_id}/...`.

Status decides who sees a term:
- `hidden` — only moderators; everyone else gets 404 for the term;
- `preliminary` — everyone, and clients mark the timetable as preliminary;
- `published` — everyone, the final timetable.

There is no stored "current" term. A term is running while today is inside its `teaching_window`; clients pick the
running term by default. Calendar integrations export every visible term and take personal groups from visible terms
that have not ended yet.
"""

from fastapi import APIRouter, HTTPException, status

from src.auth import PublicDep
from src.schedule_assistant.dependencies import ModeratorDep, TermRepoDep, is_moderator_email
from src.schedule_assistant.modules.terms.schemas import TermCreate, TermStatus, TermStatusUpdate, TermSummary

router = APIRouter(prefix="/terms", tags=["Terms"])


@router.get("/")
async def list_terms(terms: TermRepoDep, auth: PublicDep) -> list[TermSummary]:
    """Terms ordered by start date. Anonymous users and non-moderators get only visible terms."""
    return terms.list_terms(include_hidden=auth is not None and is_moderator_email(auth.user.email))


@router.post("/", status_code=status.HTTP_201_CREATED)
async def create_term(terms: TermRepoDep, _moderator: ModeratorDep, request: TermCreate) -> TermSummary:
    """Create a term, empty or copied from another term (see `copy_from`)."""
    return terms.create(request)


@router.get("/{term_id}")
async def get_term_summary(terms: TermRepoDep, term_id: str, auth: PublicDep) -> TermSummary:
    summary = terms.get(term_id)
    if summary.status == TermStatus.HIDDEN and (auth is None or not is_moderator_email(auth.user.email)):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Term not found: {term_id!r}")
    return summary


@router.patch("/{term_id}")
async def update_term_status(
    terms: TermRepoDep, _moderator: ModeratorDep, term_id: str, request: TermStatusUpdate
) -> TermSummary:
    """Change who sees the term. The name and dates are edited with the term config."""
    return terms.set_status(term_id, request.status)


@router.delete("/{term_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_term(terms: TermRepoDep, _moderator: ModeratorDep, term_id: str) -> None:
    """Delete the term with every resource, distribution upload and preference link in it."""
    terms.delete(term_id)
