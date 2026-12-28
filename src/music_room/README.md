# Music Room

The [FastAPI service](app.py) manages bookings, user roles, daily and weekly limits, schedule images, and iCalendar feeds. The [Telegram bot](../music_room_bot/) handles registration, booking dialogs, reminders, and the receptionist list. It asks for a full name in Cyrillic before booking. Room hours are **07:00–22:30 Moscow time**.

## Technologies

- **API:** Python 3.14, [FastAPI](https://fastapi.tiangolo.com/) and [Pydantic](https://docs.pydantic.dev/).
- **Bookings and users:** PostgreSQL, [SQLAlchemy](https://docs.sqlalchemy.org/) with Psycopg 3, and [Alembic](https://alembic.sqlalchemy.org/) for migrations.
- **Telegram bot:** [aiogram](https://docs.aiogram.dev/) and [aiogram-dialog](https://aiogram-dialog.readthedocs.io/), with MongoDB and PyMongo for dialog state.
- **Localization:** Babel and gettext for messages, [Fluent](https://projectfluent.org/) for dialogs.
- **Schedules and exports:** CairoSVG for schedule images, `icalendar` for calendar feeds, and `python-docx` for receptionist lists.

## Run locally

Follow the [monorepo setup](../../README.md#set-up-for-development). Run all commands below from the repository root. Use a development bot from [BotFather](https://t.me/BotFather) and run only one polling process per token.

```bash
# First run: configure Accounts and Telegram, then create the default database.
uv run scripts/prepare.py --music-room
docker compose up --wait postgres mongodb
docker compose exec postgres createdb -U postgres music_room

# Apply pending revisions before starting the API.
uv run -m src.migrations music_room
uv run -m src.music_room --reload
```

Open [Swagger UI](http://localhost:8026/docs) and use **Authorize** for protected endpoints. In another terminal, run `uv run -m src.music_room_bot`. Restart the bot after editing its code or translations.

`scripts/prepare.py` creates `settings.yaml` from the [example](../../settings.example.yaml) if missing, sets the Telegram token only in `music_room_bot_service`, and lists the required Accounts scopes. Follow [AUTH.md](../../AUTH.md#local-development) to configure each caller's credentials. Set `SETTINGS_PATH` to select another file at runtime. See the [settings schema](../../settings.schema.yaml) for all options.

| Section | Settings |
| --- | --- |
| [music_room_service](config_schema.py) | `db_url` selects the PostgreSQL database using `postgresql+psycopg://`. For reminders, enable `music_room_bot_integration` and grant `music-room-bot/s2s` to the API. The example targets `http://127.0.0.1:8027` with reminders disabled. |
| [music_room_bot_service](../music_room_bot/config_schema.py) | `music_room_integration.api_url` points to `http://127.0.0.1:8026` in the example. The bot needs `music-room/bot` and `music-room/s2s`. Match `webserver_port` to the notification URL. Set `support_contact` for banned users and `proxy_url` if Telegram requires a proxy. |

PostgreSQL stores users and bookings. MongoDB stores bot dialog state in `music_room_bot.aiogram_fsm` by default. For an existing installation, preserve its Alembic history and follow the [Redis session import procedure](../../DATABASE.md#music-room-bot-redis-to-mongodb) before starting the new bot.

## Notifications

- [Booking reminders](notifications.py): when enabled, one API worker holds a PostgreSQL advisory lock and checks bookings every minute. About an hour before a booking, it calls the bot's internal `POST /s2s/booking/notify` endpoint with service authorization. Keep this server private. Telegram updates arrive by long polling.
- [Receptionist list](../music_room_bot/app.py): the bot sends a DOCX export every Monday at `music_room_bot_service.notification_time` **in UTC**. Set `users` to the recipients' Telegram IDs. Leave `users: []` for development to disable delivery.

Both tasks run inside the application processes. No separate scheduler is required.

### One-off messages

Use a settings file containing both service sections. These commands preview recipients without sending messages or changing the database. Add `--execute` to send. Both accept `--delay` in seconds (default `0.1`).

```bash
uv run -m scripts.music_room.notify_english_named_users --months 6
uv run -m scripts.music_room.notify_still_using_music_room
```

- [Name reminders](../../scripts/music_room/notify_english_named_users.py) ask users with Latin letters and no Cyrillic in their names to update their profile if they have a booking starting on or after the cutoff (default: six months ago).
- [Still-using poll](../../scripts/music_room/notify_still_using_music_room.py) skips banned users. Users with an active or upcoming booking receive only the name reminder if applicable. Other users receive a Yes/No poll. **Successful delivery removes the user from the receptionist export** until they answer Yes or make another booking. Failed deliveries roll back the flag change.

## Localize the bot

For aiogram messages, use `_()` for immediate translation and `__()` for lazy translation. Update both English and Russian catalogs in [locales](../music_room_bot/locales/):

```bash
locales=src/music_room_bot/locales
uv run pybabel extract -k __ -o "$locales/messages.pot" src/music_room_bot
uv run pybabel update -i "$locales/messages.pot" -d "$locales" -D messages --ignore-pot-creation-date
# Edit en/LC_MESSAGES/messages.po and ru/LC_MESSAGES/messages.po under $locales.
uv run pybabel compile -d "$locales" -D messages
```

Commit the template, edited `.po` files, and compiled `.mo` files. For aiogram-dialog widgets, add each `I18NFormat` key to both [English](../music_room_bot/locales/en/LC_MESSAGES/dialog.ftl) and [Russian](../music_room_bot/locales/ru/LC_MESSAGES/dialog.ftl) Fluent files. Fluent files are loaded directly.

## Docker Compose

The [local Compose file](../../docker-compose.yaml) mounts `settings.yaml` into both containers. Set the database host in `music_room_service.db_url` to `postgres`, `music_room_service.music_room_bot_integration.api_url` to `http://music-room-bot:8027`, and `music_room_bot_service.music_room_integration.api_url` to `http://music-room-api:8000`. Use an Accounts URL reachable from each container. The default MongoDB URI already uses `mongodb` inside Docker.

Create the PostgreSQL database once as above. Compose runs migrations in the API's `pre_start` hook. Stop any local bot using the same token before enabling the `telegram-bots` profile.

```bash
docker compose --profile telegram-bots up --build --wait music-room-api music-room-bot
docker compose logs -f music-room-api music-room-bot
```

## Development checks

```bash
# With the shared test infrastructure running
uv run -m pytest tests/music_room/ tests/music_room_bot/
uv run alembic -c src/music_room/alembic.ini heads
```

See [creating Alembic revisions](../../DATABASE.md#create-and-check-revisions), [backup and restore](../../DATABASE.md#dump-and-restore), and the [testing guide](../../TESTING.md).
