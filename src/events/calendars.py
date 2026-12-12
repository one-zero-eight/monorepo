"""Shared published-only ICS business projection for browser, own and S2S feeds."""

from src.clients.clubs import ClubsClient
from src.events import repo
from src.events.ics import build_events_ics
from src.events.service import load_clubs_for_hosts, to_public_hosts


async def published_calendar(email: str | None = None, *, clubs_client: ClubsClient) -> bytes:
    events = await repo.list_all_published() if email is None else await repo.list_published_enrolled_by_email(email)
    published = [event for event in events if event.public is not None]
    all_hosts = [host for event in published if event.public for host in event.public.data.hosts]
    clubs = await load_clubs_for_hosts(all_hosts, clubs_client=clubs_client)
    hosts_by_event = {
        str(event.id): to_public_hosts(event.public.data.hosts, clubs)
        for event in published
        if event.public is not None
    }
    title = "Events from innohassle.ru" if email is None else f"{email} Events schedule from innohassle.ru"
    return build_events_ics(published, hosts_by_event, title)
