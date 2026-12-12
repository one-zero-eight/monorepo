import asyncio
import datetime as dtm
import html
import ipaddress
import socket
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, urlparse, urlunparse
from zlib import crc32

import aiofiles
import httpx
import icalendar
from fastapi import HTTPException

from src.auth.service_to_service import ServiceToServiceAuth
from src.clients.events import EventsClient
from src.clients.music_room import MusicRoomClient
from src.clients.music_room.exceptions import ApiError as MusicRoomApiError
from src.clients.room_booking import RoomBookingClient
from src.clients.room_booking.models import Booking
from src.clients.sport_v3.models import TrainingInfoPersonalSchema
from src.common_config import ServiceToServiceSettings
from src.inh_accounts_sdk import InNoHassleAccounts
from src.logging_ import logger
from src.schedule.config import settings
from src.schedule.modules.event_groups.repository import SqlEventGroupRepository
from src.schedule.modules.predefined.repository import predefined_repository
from src.schedule.modules.schedule_assistant.client import ScheduleAssistantClient
from src.schedule.modules.sport.client import SportScheduleClient
from src.schedule.modules.users.schemas import ViewUser
from src.schedule.utils import aware_utcnow, get_base_calendar, locate_ics_by_path

TIMEOUT = 60
MAX_SIZE = 10 * 1024 * 1024
MOSCOW_TZ = dtm.timezone(dtm.timedelta(hours=3), name="Europe/Moscow")


class InternalIntegrationClients:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport
        self._accounts: InNoHassleAccounts | None = None
        self._events: EventsClient | None = None
        self._room_booking: RoomBookingClient | None = None
        self._music_room: MusicRoomClient | None = None
        self._sessions: dict[str, httpx.AsyncClient] = {}
        self._sport_http: httpx.AsyncClient | None = None

    def start(self, accounts: InNoHassleAccounts) -> None:
        self._accounts = accounts
        if settings.events_integration is not None:
            self.events()
        if settings.room_booking_integration is not None:
            self.room_booking()
        if settings.music_room_integration is not None:
            self.music_room()

    def _session(self, aud: str, integration: ServiceToServiceSettings) -> tuple[httpx.AsyncClient, str]:
        if self._accounts is None:
            raise RuntimeError("Schedule integrations have not been started")
        if aud not in self._sessions:
            self._sessions[aud] = httpx.AsyncClient(transport=self._transport)
        http = self._sessions[aud]
        auth = ServiceToServiceAuth(self._accounts, integration, audience=aud)
        http.auth = auth
        return http, auth.api_url

    def _configured(self, aud: str, integration: ServiceToServiceSettings) -> bool:
        http = self._sessions.get(aud)
        return http is not None and isinstance(http.auth, ServiceToServiceAuth) and http.auth.target is integration

    def events(self) -> EventsClient:
        integration = settings.events_integration
        if integration is None:
            raise HTTPException(status_code=404, detail="Events are not configured")
        if self._events is None or not self._configured("events", integration):
            http, api_url = self._session("events", integration)
            self._events = EventsClient(http, api_url, timeout=TIMEOUT)
        return self._events

    def room_booking(self) -> RoomBookingClient:
        integration = settings.room_booking_integration
        if integration is None:
            raise HTTPException(status_code=404, detail="Room booking service is not configured")
        if self._room_booking is None or not self._configured("room-booking", integration):
            http, api_url = self._session("room-booking", integration)
            self._room_booking = RoomBookingClient(http, api_url, timeout=TIMEOUT)
        return self._room_booking

    def music_room(self) -> MusicRoomClient:
        integration = settings.music_room_integration
        if integration is None:
            raise HTTPException(status_code=404, detail="Music room is not configured")
        if self._music_room is None or not self._configured("music-room", integration):
            http, api_url = self._session("music-room", integration)
            self._music_room = MusicRoomClient(http, api_url, timeout=TIMEOUT)
        return self._music_room

    def sport(self, token: str) -> SportScheduleClient:
        if self._sport_http is None:
            self._sport_http = httpx.AsyncClient()
            self._sessions["sport"] = self._sport_http
        return SportScheduleClient(
            self._sport_http, base_url=settings.sport_integration.api_url, token=token, timeout=TIMEOUT
        )

    async def aclose(self) -> None:
        for http in self._sessions.values():
            await http.aclose()
        self._sessions.clear()
        self._accounts = None
        self._music_room = self._room_booking = self._events = self._sport_http = None


_internal_integration_clients = InternalIntegrationClients()


def start_internal_integration_clients(accounts: InNoHassleAccounts) -> None:
    _internal_integration_clients.start(accounts)


async def close_internal_integration_clients() -> None:
    await _internal_integration_clients.aclose()


def _as_event(component: object) -> icalendar.Event:
    return cast(icalendar.Event, component)


def _prop_dt(prop: object) -> dtm.datetime:
    return cast(dtm.datetime, cast(Any, prop).dt)


def _prop_str(prop: object) -> str:
    return str(cast(Any, prop))


def _to_ical_str(prop: object) -> str:
    raw = cast(Any, prop).to_ical()
    return raw.decode(encoding="utf-8") if isinstance(raw, bytes) else str(raw)


def _pin_public_https_url(url: str) -> tuple[str, str]:
    """Validate a user-provided HTTPS URL and pin it to a resolved public IP.

    Returns ``(pinned_url, hostname)`` so the request connects to the verified IP
    while TLS SNI / Host still use the original hostname (DNS-rebinding safe).
    """
    parsed = urlparse(url)

    if parsed.scheme.lower() != "https":
        raise HTTPException(status_code=400, detail="Only https URLs are allowed")
    if parsed.hostname is None:
        raise HTTPException(status_code=400, detail="URL must contain a hostname")
    if parsed.port is not None:
        raise HTTPException(status_code=400, detail="Explicit port in URL is not allowed")
    if parsed.username is not None or parsed.password is not None:
        raise HTTPException(status_code=400, detail="User info in URL is not allowed")

    hostname = parsed.hostname
    try:
        addrinfo = socket.getaddrinfo(hostname, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise HTTPException(status_code=400, detail=f"Could not resolve hostname: {hostname}") from e

    if not addrinfo:
        raise HTTPException(status_code=400, detail=f"Could not resolve hostname: {hostname}")

    pinned_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    for entry in addrinfo:
        ip = ipaddress.ip_address(entry[4][0])
        if not ip.is_global:
            raise HTTPException(status_code=400, detail=f"URL resolves to non-public IP: {ip}")
        # Prefer IPv4: production egress is often IPv4-only.
        if pinned_ip is None or (pinned_ip.version == 6 and ip.version == 4):
            pinned_ip = ip

    if pinned_ip is None:
        raise HTTPException(status_code=400, detail=f"Could not resolve hostname: {hostname}")

    netloc = f"[{pinned_ip}]" if pinned_ip.version == 6 else str(pinned_ip)
    pinned_url = urlunparse(("https", netloc, parsed.path, parsed.params, parsed.query, ""))
    return pinned_url, hostname


async def generate_ics_from_url(
    url: str, headers: dict | None = None, should_validate_url=True
) -> AsyncGenerator[bytes]:
    request_url = url
    request_headers = dict(headers or {})
    sni_hostname: str | None = None

    if should_validate_url:
        request_url, sni_hostname = _pin_public_https_url(url)
        request_headers.setdefault("Host", sni_hostname)

    async with httpx.AsyncClient() as client:
        try:
            request = client.build_request("GET", request_url, timeout=TIMEOUT, headers=request_headers)
            if sni_hostname is not None:
                request.extensions["sni_hostname"] = sni_hostname
            response = await client.send(request, follow_redirects=False)
            logger.info(f"Response: {response.status_code}, {response.headers}")
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            # reraise as HTTPException
            raise HTTPException(
                status_code=400,
                detail=f"Error fetching calendar from {url}, {e.response.status_code}: {e.response.text}",
            ) from e

        _size = response.headers.get("Content-Length")
        if _size is not None:
            content_length = int(_size)
            if content_length > MAX_SIZE:
                raise HTTPException(status_code=400, detail=f"File is too big: {content_length}")

        ics_content = await response.aread()
        if len(ics_content) > MAX_SIZE:
            raise HTTPException(status_code=400, detail="File is too big")
        try:
            calendar = icalendar.Calendar.from_ical(ics_content)
        except ValueError as e:
            raise HTTPException(status_code=400, detail="Invalid ICS format") from e

        yield calendar.to_ical()


async def _generate_ics_from_multiple(
    user: ViewUser,
    *ics: Path,
    external_ics: bytes | None = None,
) -> AsyncGenerator[bytes]:
    async def _async_read_schedule(ics_path: Path):
        async with aiofiles.open(ics_path) as f:
            content = await f.read()
            return icalendar.Calendar.from_ical(content)

    tasks = [_async_read_schedule(ics_path) for ics_path in ics]
    calendars = await asyncio.gather(*tasks)
    main_calendar = get_base_calendar()
    main_calendar["x-wr-calname"] = f"{user.email} schedule from innohassle.ru"
    ical_bytes = main_calendar.to_ical()
    # remove END:VCALENDAR
    ical_bytes = ical_bytes.removesuffix(b"END:VCALENDAR\r\n")
    yield ical_bytes

    for calendar in calendars:
        calendar: icalendar.Calendar
        vevents = calendar.walk(name="VEVENT")
        for vevent in vevents:
            vevent: icalendar.Event
            vevent["x-wr-origin"] = calendar["x-wr-calname"]
            yield vevent.to_ical()
    if external_ics is not None:
        external_calendar = icalendar.Calendar.from_ical(external_ics)
        for component in external_calendar.walk(name="VEVENT"):
            vevent = _as_event(component)
            yield vevent.to_ical()
    yield b"END:VCALENDAR"


async def selected_event_group_aliases(user: ViewUser, assistant: ScheduleAssistantClient | None) -> set[str]:
    predefined = await predefined_repository.get_user_predefined(user.email, assistant)
    return (set(user.favorite_event_groups) | set(predefined)) - set(user.hidden_event_groups)


async def get_personal_event_groups_ics(
    user: ViewUser,
    event_groups: SqlEventGroupRepository,
    assistant: ScheduleAssistantClient | None,
) -> AsyncGenerator[bytes]:
    nonhidden = await selected_event_group_aliases(user, assistant)
    paths = set()
    external_aliases = set(nonhidden)
    for event_group_alias in nonhidden:
        event_group = await event_groups.read_by_alias(event_group_alias)
        if event_group is None:
            continue
        external_aliases.discard(event_group_alias)
        if event_group.path is None:
            raise HTTPException(status_code=501, detail=f"Local event group {event_group_alias} has no static ICS")
        try:
            ics_path = locate_ics_by_path(event_group.path)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        paths.add(ics_path)
    external_ics = None
    if external_aliases:
        if assistant is None:
            raise HTTPException(status_code=502, detail="Schedule Assistant integration is not configured")
        external_ics = await assistant.get_event_groups_ics(sorted(external_aliases))
    ical_generator = _generate_ics_from_multiple(
        user,
        *paths,
        external_ics=external_ics,
    )
    return ical_generator


async def _generate_music_room_ics(user_id: int | None = None) -> AsyncGenerator[bytes]:
    if settings.music_room_integration is None:
        raise HTTPException(status_code=404, detail="Music room is not configured")
    client = _internal_integration_clients.music_room()
    try:
        content = await client.s2s_get_music_room_ics() if user_id is None else await client.s2s_get_user_ics(user_id)
    except MusicRoomApiError as error:
        raise HTTPException(
            status_code=400,
            detail=f"Error fetching calendar from Music Room, {error.status_code}: {error.raw_body}",
        ) from error
    if len(content.encode("utf-8")) > MAX_SIZE:
        raise HTTPException(status_code=400, detail="File is too big")
    try:
        calendar = icalendar.Calendar.from_ical(content)
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Invalid ICS format") from error
    yield calendar.to_ical()


async def get_music_room_ics() -> AsyncGenerator[bytes]:
    if settings.music_room_integration is None:
        raise HTTPException(status_code=404, detail="Music room is not configured")
    return _generate_music_room_ics()


async def get_personal_music_room_ics(user: ViewUser) -> AsyncGenerator[bytes]:
    if settings.music_room_integration is None:
        raise HTTPException(status_code=404, detail="Music room is not configured")
    client = _internal_integration_clients.music_room()
    user_id = await client.s2s_get_user_id(email=user.email)
    if user_id is None:
        raise HTTPException(status_code=404, detail="User not found in music room service")
    return _generate_music_room_ics(user_id)


async def get_all_events_ics(only_published: bool = True) -> bytes:
    """The current Events contract exposes published events only."""
    if not only_published:
        raise HTTPException(status_code=400, detail="Events only supports published calendar exports")
    content = await _internal_integration_clients.events().events_s2s_get_events_ics()
    return content.encode("utf-8")


async def get_personal_events_ics(user: ViewUser) -> bytes:
    """Export published enrolled events by explicit email, using the process service credential."""
    content = await _internal_integration_clients.events().events_s2s_get_user_events_ics(user.email)
    return content.encode("utf-8")


async def get_personal_sport_ics(user: ViewUser, accounts: InNoHassleAccounts) -> bytes:
    """Export checked-in trainings from the Sport v3 personal schedule."""

    def _training_to_vevent(personal: TrainingInfoPersonalSchema) -> icalendar.Event:
        training = personal.training
        hash_ = crc32(str(training.id).encode("utf-8"))
        uid = f"sport-{abs(hash_):x}@innohassle.ru"

        vevent = icalendar.Event()
        vevent.add("uid", uid)
        vevent.add("dtstamp", icalendar.vDatetime(_now))
        vevent.add("summary", training.display_name)
        if training.is_all_day:
            vevent.add("dtstart", icalendar.vDate(training.start.date()))
            vevent.add("dtend", icalendar.vDate(training.end.date() + dtm.timedelta(days=1)))
        else:
            vevent.add("dtstart", icalendar.vDatetime(training.start.astimezone(dtm.UTC)))
            vevent.add("dtend", icalendar.vDatetime(training.end.astimezone(dtm.UTC)))
        if training.training_location is not None:
            vevent.add("location", training.training_location.name)
        vevent.add("x-sport-training-id", training.id)
        vevent.add("x-sport-checked-in", personal.checked_in)
        vevent.add("x-sport-can-checkin", personal.can_check_in)
        return vevent

    if user.innohassle_id is None:
        raise HTTPException(status_code=404, detail="User has no innohassle account linked")

    main_calendar = get_base_calendar()
    main_calendar["x-wr-calname"] = f"{user.email} Sport schedule from innohassle.ru"

    sport_token = await accounts.get_sport_token(user.innohassle_id)
    _now = aware_utcnow()
    _start = _now - dtm.timedelta(days=7)
    _end = _now + dtm.timedelta(days=7)

    client = _internal_integration_clients.sport(sport_token)
    trainings = await client.get_personal_schedule(start=_start, end=_end)

    for training in trainings:
        if not training.checked_in:
            continue
        event = _training_to_vevent(training)
        main_calendar.add_component(event)

    return main_calendar.to_ical()


def _moodle_course_name(event: icalendar.Event) -> str:
    categories = _to_ical_str(event["categories"])
    return html.unescape(categories.split("]")[1].replace(r"\;", ";"))


def _moodle_make_deadline(event: icalendar.Event) -> icalendar.Event:
    new = icalendar.Event()
    end = _prop_dt(event["dtend"]).astimezone(MOSCOW_TZ)
    new.add("dtstart", end.date())
    new["uid"] = event["uid"]
    new["dtstamp"] = event["dtstamp"]
    course_name = _moodle_course_name(event)
    new["summary"] = _prop_str(event["summary"]) + f" - {course_name}"
    new["description"] = "\n".join(
        [
            f"Course: {course_name}",
            f"Due to: {end.timetz().isoformat()}",
            _prop_str(event["description"]) if event.get("description") else "",
        ]
    ).strip()
    return new


def _moodle_create_quiz(
    quiz_name: str, opens: icalendar.Event, closes: icalendar.Event | None = None
) -> icalendar.Event:
    new = icalendar.Event()
    start = _prop_dt(opens["dtstart"]).astimezone(MOSCOW_TZ)
    due: dtm.datetime | None = None
    if closes:
        due = _prop_dt(closes["dtend"]).astimezone(MOSCOW_TZ)
    if due and start.date() != due.date():  # Display only on deadline day
        new.add("dtstart", due.date())
    else:
        new["dtstart"] = icalendar.vDatetime(start)
        if due:
            new["dtend"] = icalendar.vDatetime(due)

    new["uid"] = opens["uid"]
    new["dtstamp"] = opens["dtstamp"]
    course_name = _moodle_course_name(opens)
    new["summary"] = quiz_name + f" - {course_name}"

    new["description"] = "\n".join(
        [
            f"Course: {course_name}",
            _prop_str(opens["description"]) if opens.get("description") else "",
            f"Due to: {due.timetz().isoformat()}" if due else "",
        ]
    ).strip()

    new["color"] = "darkorange"
    return new


def _moodle_quiz_suffix(event_name: str) -> tuple[str, str] | None:
    """Return (kind, quiz_name) for open/close markers, else None."""
    for kind, suffix in (
        ("opens", "opens"),
        ("opens", "открывается"),
        ("closes", "closes"),
        ("closes", "закрывается"),
    ):
        if event_name.endswith(suffix):
            return kind, event_name[: -len(suffix)].strip()
    return None


def fix_moodle_events(calendar: icalendar.Calendar) -> icalendar.Calendar:
    """Normalize Moodle VEVENTs: pair quiz open/close per course, deadlines, drop attendance."""
    fixed_calendar = get_base_calendar()
    fixed_calendar["x-wr-calname"] = "Moodle"

    fixed_events: list[icalendar.Event] = []
    # Key by (quiz_name, course) so same-named activities on different courses do not collide.
    quiz_opens: dict[tuple[str, str], icalendar.Event] = {}
    quiz_closes: dict[tuple[str, str], icalendar.Event] = {}

    for raw_event in calendar.walk(name="VEVENT"):
        event = _as_event(raw_event)
        event_name = _prop_str(event["summary"]).strip()
        if "Attendance" in event_name or "Посещаемость" in event_name:
            continue

        event_timedelta = _prop_dt(event["dtend"]) - _prop_dt(event["dtstart"])
        if event_timedelta == dtm.timedelta():
            marker = _moodle_quiz_suffix(event_name)
            if marker is not None:
                kind, quiz_name = marker
                course_name = _moodle_course_name(event)
                key = (quiz_name, course_name)
                if kind == "opens":
                    if key in quiz_opens:
                        logger.warning(f"Quiz open '{quiz_name}' for course '{course_name}' appears twice")
                    quiz_opens[key] = event
                else:
                    if key in quiz_closes:
                        logger.warning(f"Quiz close '{quiz_name}' for course '{course_name}' appears twice")
                    quiz_closes[key] = event
            else:
                fixed_events.append(_moodle_make_deadline(event))
            continue

        categories = _to_ical_str(event["categories"])
        if categories:
            if "]" in categories:
                course_name = categories.split("]")[1]
            else:
                course_name = categories
            event["summary"] = _prop_str(event["summary"]) + f" - {course_name}"
            description = _prop_str(event["description"]) if event.get("description") else ""
            event["description"] = "\n".join(
                [
                    f"Course: {course_name}",
                    description,
                ]
            )

        start_prop = event["dtstart"]
        if start_prop:
            event["dtstart"] = icalendar.vDatetime(_prop_dt(start_prop).astimezone(MOSCOW_TZ))

        end_prop = event["dtend"]
        if end_prop:
            event["dtend"] = icalendar.vDatetime(_prop_dt(end_prop).astimezone(MOSCOW_TZ))

        fixed_events.append(event)

    for key, opens in quiz_opens.items():
        quiz_name, _course = key
        closes = quiz_closes.pop(key, None)
        fixed_events.append(_moodle_create_quiz(quiz_name, opens, closes))

    # Orphan closes (no matching open for that course) become deadlines instead of being dropped.
    for closes in quiz_closes.values():
        fixed_events.append(_moodle_make_deadline(closes))

    for event in fixed_events:
        event["color"] = "darkorange"
        fixed_calendar.add_component(event)

    return fixed_calendar


async def get_moodle_ics(user: ViewUser) -> bytes:
    """
    Get schedule in ICS format for the user from user link to moodle calendar;
    """

    async def read_moodle_schedule(url: str) -> icalendar.Calendar:
        _generator = generate_ics_from_url(url)
        content = "".join([bytes_data.decode("utf-8") async for bytes_data in _generator if bytes_data is not None])
        calendar = icalendar.Calendar.from_ical(content)
        return calendar

    token = user.moodle_calendar_authtoken
    if token is None:
        raise HTTPException(status_code=404, detail="Moodle calendar token is not configured")
    encoded_token = quote(token)
    user_moodle_calendar_url = (
        f"https://moodle.innopolis.university/calendar/export_execute.php?"
        f"userid={user.moodle_userid}&authtoken={encoded_token}&preset_what=all&preset_time=custom"
    )
    moodle_calendar = await read_moodle_schedule(user_moodle_calendar_url)
    calendar = fix_moodle_events(moodle_calendar)
    return calendar.to_ical()


async def get_personal_room_bookings(user: ViewUser) -> bytes:
    """
    GET */s2s/user/{user_id}/bookings

    [
        {
            "id": 0,
            "room_id": "string",
            "title": "string",
            "start": "2026-02-04T20:07:51.866Z",
            "end": "2026-02-04T20:07:51.866Z"
        }
    ]
    """

    def _booking_to_vevent(booking: Booking) -> icalendar.Event:
        string_to_hash = str(booking.outlook_booking_id)
        hash_ = crc32(string_to_hash.encode("utf-8"))
        uid = f"room-booking-{abs(hash_):x}@innohassle.ru"

        vevent = icalendar.Event()
        vevent.add("uid", uid)
        vevent.add("dtstamp", icalendar.vDatetime(now_utc))

        vevent.add("summary", booking.title)
        if booking.room_id:
            vevent.add("location", booking.room_id)

        _dtstart = booking.start
        if _dtstart.tzinfo is None:
            _dtstart = _dtstart.replace(tzinfo=dtm.UTC)
        _dtstart = _dtstart.astimezone(MOSCOW_TZ)

        _dtend = booking.end
        if _dtend.tzinfo is None:
            _dtend = _dtend.replace(tzinfo=dtm.UTC)
        _dtend = _dtend.astimezone(MOSCOW_TZ)

        vevent.add("dtstart", icalendar.vDatetime(_dtstart))
        vevent.add("dtend", icalendar.vDatetime(_dtend))
        vevent.add("x-room-booking-id", booking.outlook_booking_id)
        return vevent

    if settings.room_booking_integration is None:
        raise HTTPException(status_code=404, detail="Room booking service is not configured")
    if user.innohassle_id is None:
        raise HTTPException(status_code=404, detail="User has no innohassle account linked")

    main_calendar = get_base_calendar()
    main_calendar["x-wr-calname"] = f"{user.email} Room bookings from innohassle.ru"

    now_utc = dtm.datetime.now(dtm.UTC)
    start_of_day = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)

    bookings = await _internal_integration_clients.room_booking().room_booking_s2s_get_user_bookings(
        user.innohassle_id,
        start=start_of_day,
        end=now_utc + dtm.timedelta(days=14),
    )

    for booking in bookings:
        event = _booking_to_vevent(booking)
        main_calendar.add_component(event)

    ical_bytes = main_calendar.to_ical()
    return ical_bytes
