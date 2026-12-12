from enum import StrEnum

ACCOUNTS_ID_PATTERN = r"[0-9a-f]{24}"
ACCOUNTS_ID_HEADER = "X-Innohassle-User-Id"
TELEGRAM_ID_HEADER = "X-Telegram-User-Id"


class Service(StrEnum):
    SCHEDULE = "schedule"
    SCHEDULE_ASSISTANT = "schedule-assistant"
    ROOM_BOOKING = "room-booking"
    EVENTS = "events"
    CLUBS = "clubs"
    MAPS = "maps"
    MUSIC_ROOM = "music-room"
    MUSIC_ROOM_BOT = "music-room-bot"
    PRINTERS = "printers"
    WHEN2MEET = "when2meet"


class ServiceProfile(StrEnum):
    S2S = "s2s"
    BOT = "bot"
    AI_TOOLS = "ai-tools"


class ServiceScope(StrEnum):
    SCHEDULE_IMPORT = "schedule/import-schedule"
    SCHEDULE_AI_TOOLS = "schedule/ai-tools"
    SCHEDULE_ASSISTANT_S2S = "schedule-assistant/s2s"
    SCHEDULE_ASSISTANT_AI_TOOLS = "schedule-assistant/ai-tools"
    ROOM_BOOKING_S2S = "room-booking/s2s"
    ROOM_BOOKING_AI_TOOLS = "room-booking/ai-tools"
    EVENTS_S2S = "events/s2s"
    EVENTS_AI_TOOLS = "events/ai-tools"
    CLUBS_S2S = "clubs/s2s"
    CLUBS_AI_TOOLS = "clubs/ai-tools"
    MAPS_AI_TOOLS = "maps/ai-tools"
    MUSIC_ROOM_S2S = "music-room/s2s"
    MUSIC_ROOM_AI_TOOLS = "music-room/ai-tools"
    MUSIC_ROOM_BOT = "music-room/bot"
    MUSIC_ROOM_BOT_S2S = "music-room-bot/s2s"
    PRINTERS_BOT = "printers/bot"
    WHEN2MEET_AI_TOOLS = "when2meet/ai-tools"
