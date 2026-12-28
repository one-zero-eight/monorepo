import datetime as dtm

from beanie import PydanticObjectId
from beanie.odm.queries.update import UpdateResponse

from src.events.mongo import Draft, Event, EventData, HostType, PublicEvent, Submission
from src.events.service import utcnow


async def create(creator_id: str, data: EventData) -> Event:
    return await Event(
        creator_id=creator_id,
        invitations=[],
        draft=Draft(revision=utcnow(), data=data),
    ).create()


async def get(id: PydanticObjectId) -> Event | None:
    return await Event.get(id)


async def list_by_creator(creator_id: str) -> list[Event]:
    return await Event.find(Event.creator_id == creator_id).to_list()


async def list_accessible_drafts(creator_id: str, club_ids: list[str]) -> list[Event]:
    """Drafts the user created, co-hosts, or has a pending invitation for."""
    clauses: list[dict] = [{"creator_id": creator_id}]
    if club_ids:
        clauses.extend(
            (
                {"invitations": {"$in": club_ids}},
                {"draft.data.hosts": {"$elemMatch": {"type": HostType.CLUB, "club_id": {"$in": club_ids}}}},
            )
        )
    return await Event.find({"$or": clauses}).to_list()


async def list_with_submission() -> list[Event]:
    return await Event.find({"submission": {"$ne": None}}).to_list()


async def list_with_submission_by_creator(creator_id: str) -> list[Event]:
    return await Event.find({"creator_id": creator_id, "submission": {"$ne": None}}).to_list()


async def list_published(from_dt: dtm.datetime, to_dt: dtm.datetime, club_id: str | None = None) -> list[Event]:
    query = {"public": {"$ne": None}, "public.data.starts_at": {"$gte": from_dt, "$lte": to_dt}}
    if club_id is not None:
        query["public.data.hosts"] = {"$elemMatch": {"type": HostType.CLUB, "club_id": club_id}}
    return await Event.find(query).to_list()


async def list_all_published() -> list[Event]:
    return await Event.find({"public": {"$ne": None}}).to_list()


async def list_published_enrolled_by_email(email: str) -> list[Event]:
    return await Event.find({"public": {"$ne": None}, "public.enrolled_emails": email}).to_list()


async def enroll(id: PydanticObjectId, email: str) -> Event | None:
    # Check capacity in the same write as enrollment. Repeating an enrollment is valid even when full.
    count = {"$size": {"$ifNull": ["$public.enrolled_emails", []]}}
    return await Event.find_one(
        Event.id == id,
        {"public": {"$ne": None}},
        {
            "$or": [
                {"public.enrolled_emails": email},
                {"public.data.enrollment.capacity": None},
                {"$expr": {"$lt": [count, "$public.data.enrollment.capacity"]}},
            ]
        },
    ).update({"$addToSet": {"public.enrolled_emails": email}}, response_type=UpdateResponse.NEW_DOCUMENT)


async def unenroll(id: PydanticObjectId, email: str) -> Event | None:
    return await Event.find_one(Event.id == id, {"public": {"$ne": None}}).update(
        {"$pull": {"public.enrolled_emails": email}}, response_type=UpdateResponse.NEW_DOCUMENT
    )


async def publish(id: PydanticObjectId, submission: Submission, public: PublicEvent) -> None:
    # Keep the enrollment list as it is at publication time, not as it was when moderation started.
    publication = {"$literal": public.model_dump(exclude={"enrolled_emails"})}
    enrolled = {"$ifNull": ["$public.enrolled_emails", []]}
    fields = {
        "submission": {"$literal": submission.model_dump()},
        "public": {"$mergeObjects": [publication, {"enrolled_emails": enrolled}]},
    }
    await Event.find_one(Event.id == id).update([{"$set": fields}])
