# InNoHassle Monorepo

## About

This is the monorepo for backend services and Telegram bots of the InNoHassle ecosystem. APIs are FastAPI ASGI applications.

- Clubs service - Innopolis University student clubs management system to view clubs, add new clubs, and edit their descriptions and logos.
- Forms - managing Yandex Forms links and generating signed prefilled URLs for authenticated users.
- Guard - gating access to Google Spreadsheets by requiring InNoHassle Accounts authentication before adding users.
- Maps - hosting Innopolis University maps to view them on innohassle.ru.
- Music Room - booking the music room, schedule calendars, and its separate Telegram bot.
- Printers - PDF preparation, CUPS printing, eSCL scanning and auto-crop, with a separate Telegram bot.
- Room booking - view and manage room bookings at innohassle.ru via integration with Microsoft Outlook.
- Schedule - aggregate university schedules, personalize favorites, and export ICS calendars at [innohassle.ru/schedule](https://innohassle.ru/schedule).
- Schedule Assistant - build and manage academic schedules, validate placement issues.
- Student Affairs - omnidesk authentication via SSO for Student Affairs department to issue tickets.
- Table Tennis - leaderboard and queue for the [Innopolis University table tennis club](https://innohassle.ru/clubs/inno-table-tennis).
- Timer - timers for exams, hackathons, pomodoro.
- When2Meet - meeting availability planner for the InNoHassle ecosystem.

### Technologies

- [Python 3.14](https://www.python.org/downloads/) & [uv](https://docs.astral.sh/uv/)
- [FastAPI](https://fastapi.tiangolo.com/)
- Database and ORM: [MongoDB](https://www.mongodb.com/) & [Beanie](https://beanie-odm.dev/); [PostgreSQL](https://www.postgresql.org/) & [SQLAlchemy](https://www.sqlalchemy.org/)
- File storage: [MinIO](https://github.com/minio/minio)
- Formatting and linting: [Ruff](https://docs.astral.sh/ruff/), [prek](https://prek.j178.dev/)
- Type checking: [ty](https://docs.astral.sh/ty/)
- Testing: [pytest](https://docs.pytest.org)
- CI/CD: [Docker](https://www.docker.com/), [Docker Compose](https://docs.docker.com/compose/),
  [GitHub Actions](https://github.com/features/actions)

## Contributing

We are open to contributions of any kind.
You can help us with code, bugs, design, documentation, media, new ideas, etc.
If you are interested in contributing, please read
our [contribution guide](https://github.com/one-zero-eight/.github/blob/main/CONTRIBUTING.md).


## Development

### Set up for development

1. Install [uv](https://docs.astral.sh/uv/), [Docker](https://docs.docker.com/engine/install/), and Docker Compose **5.3.1** (minimum **5.3.0**, required for `pre_start` hooks).
2. Install dependencies (on Linux, install the CUPS development headers first, e.g. `libcups2-dev` on Debian/Ubuntu, to build `pycups`):
   ```bash
   uv sync
   ```
   `uv sync` installs all service dependency groups by default. See [pyproject.toml](pyproject.toml) for details.
3. Install prek hooks:
   ```bash
   uv run prek install --overwrite --prepare-hooks -t pre-commit -t commit-msg
   ```
4. Start the local databases and object storage:
   ```bash
   docker compose up --wait mongodb minio postgres
   ```
5. Create `settings.yaml` and configure the Accounts API token:
   ```bash
   uv run scripts/prepare.py
   ```
   Add `--music-room` or `--printers` to set the Telegram token for both the API and bot. Press Enter to skip. See [settings.schema.yaml](settings.schema.yaml) for all settings.
6. If your service needs a database, [create it and apply migrations](#database-migrations) before starting the API.

### Run a service

Run the command from the repository root. Open the **Swagger UI** link to try the API. For protected endpoints, select **Authorize** first.

| Service | Terminal command | Swagger UI |
| --- | --- | --- |
| **[Board Games](src/board_games/)** | `uv run -m src.board_games --reload` | [localhost:8016](http://localhost:8016/docs) |
| **[Clubs](src/clubs/)** | `uv run -m src.clubs --reload` | [localhost:8014](http://localhost:8014/docs) |
| **[Events](src/events/)** | `uv run -m src.events --reload` | [localhost:8021](http://localhost:8021/docs) |
| **[Forms](src/forms/)** | `uv run -m src.forms --reload` | [localhost:8017](http://localhost:8017/docs) |
| **[Guard](src/guard/)** | `uv run -m src.guard --reload` | [localhost:8013](http://localhost:8013/docs) |
| **[Maps](src/maps/)** | `uv run -m src.maps --reload` | [localhost:8009](http://localhost:8009/docs) |
| **[Music Room](src/music_room/)** | `uv run -m src.music_room --reload` | [localhost:8026](http://localhost:8026/docs) |
| **[Printers](src/printers/)** | `uv run -m src.printers --reload` | [localhost:8028](http://localhost:8028/docs) |
| **[Room Booking](src/room_booking/)** | `uv run -m src.room_booking --reload` | [localhost:8008](http://localhost:8008/docs) |
| **[Schedule](src/schedule/)** | `uv run -m src.schedule --reload` | [localhost:8024](http://localhost:8024/docs) |
| **[Schedule Assistant](src/schedule_assistant/)** | `uv run -m src.schedule_assistant --reload` | [localhost:8012](http://localhost:8012/docs) |
| **[Student Affairs](src/student_affairs/)** | `uv run -m src.student_affairs --reload` | [localhost:8015](http://localhost:8015/docs) |
| **[Table Tennis](src/tabletennis/)** | `uv run -m src.tabletennis --reload` | [localhost:8023](http://localhost:8023/docs) |
| **[Timer](src/timer/)** | `uv run -m src.timer --reload` | [localhost:8025](http://localhost:8025/docs) |
| **[When2Meet](src/when2meet/)** | `uv run -m src.when2meet --reload` | [localhost:8020](http://localhost:8020/docs) |

Before starting Printers for the first time, download the auto-crop model with `uv run scripts/printers/download_auto_crop_model.py`.

For Telegram bots, start the corresponding API first, then run the bot in a separate terminal with a development token:

- **[Music Room bot](src/music_room_bot/)**: `uv run -m src.music_room_bot`
- **[Printers bot](src/printers_bot/)**: `uv run -m src.printers_bot`

### IDE setup

<details>
<summary>VS Code</summary>

Install **Python**, **Ruff**, and **ty** from the [recommended extensions](.vscode/extensions.json). Open **Run and Debug**, select a service from the [launch configurations](.vscode/launch.json), and press **F5**.

If you use **ty**, disable other Python type checkers in `settings.json` to avoid duplicate diagnostics. Keep only the entries for extensions you use.

```json
{
  "python.languageServer": "None",
  "python.analysis.typeCheckingMode": "off",
  "cursorpyright.disableLanguageServices": true,
  "cursorpyright.analysis.typeCheckingMode": "off",
  "basedpyright.disableLanguageServices": true,
  "basedpyright.analysis.typeCheckingMode": "off",
  "pyright.disableLanguageServices": true,
  "pyright.analysis.typeCheckingMode": "off"
}
```

</details>

<details>
<summary>PyCharm</summary>

Select a service in the toolbar and click **Run**. To [create a run configuration](https://www.jetbrains.com/help/pycharm/run-debug-configuration.html#createExplicitly), use the module name from the table (for example, `src.clubs`), set `--reload` as the API parameter, and use the repository root as the working directory.

Recommended plugins:

- [Ruff](https://plugins.jetbrains.com/plugin/20574-ruff) for linting and formatting. Enable **Use ruff format** in the plugin settings.
- [Pydantic](https://plugins.jetbrains.com/plugin/12861-pydantic) for type hints.
- [Conventional Commit](https://plugins.jetbrains.com/plugin/13389-conventional-commit) for writing [conventional commits](https://www.conventionalcommits.org/en/v1.0.0/).

</details>

### Database migrations

For services listed in [DATABASE.md](DATABASE.md#migrations), run `uv run -m src.migrations <service>` before starting the API. Use the module name without `src.`. For example, to set up Timer with its default PostgreSQL database:

```bash
docker compose exec postgres createdb -U postgres timer  # first time only
uv run -m src.migrations timer
```

### One-off Telegram messages

Run from the repository root with `settings.yaml` or `SETTINGS_PATH`. Music Room needs both its API and bot sections; Printers uses its bot section. These commands preview by default. **Add `--execute` to send.**

```bash
uv run -m scripts.music_room.notify_english_named_users --months 6
uv run -m scripts.music_room.notify_still_using_music_room
uv run -m scripts.printers.send_one_message --chat-id 12345 --message-text 'Printer maintenance today'
uv run -m scripts.printers.mailing_list --chat-id @one_zero_eight --message-id 42 \
  --mailing-list-path /private/recipients.txt --already-sent-path /private/post-42.txt
```

The first command reminds users with Latin-only names and a booking since the cutoff to enter their names in Russian. The second skips banned users and sends a poll to users without active or upcoming bookings. A successful poll delivery excludes the user from the receptionist export until they answer Yes or make a booking. Users with an active or upcoming booking receive only the name reminder if applicable.

For forwarding, use one numeric Telegram ID per line. Keep recipient files outside Git. Reuse the same checkpoint to resume a campaign and start a new file for each new post.

### Testing

Testing guidelines, infrastructure details, and common pytest commands are documented in [TESTING.md](./TESTING.md).

Start the shared MongoDB, MinIO, and PostgreSQL test infrastructure:

```bash
docker compose -f docker-compose.test.yaml up --wait
```

The local lazytainer stack stops after one hour of inactivity. Tests and fixtures never launch Docker internally. CI uses native GitHub Actions `services` with the same images, test credentials, and host ports, without Compose/lazytainer setup or teardown steps.

Run all tests from the repository root in one invocation:

```bash
uv run -m pytest
```

You can also select multiple suites or enable parallel workers:

```bash
uv run -m pytest tests/clubs/ tests/when2meet/
uv run -m pytest -n auto --dist=loadscope
```

For another service, replace the suite path. To rerun only failed tests within a suite:

```bash
uv run -m pytest tests/clubs/ --lf
```

### How to update dependencies

1. Run `uv sync --upgrade` to update uv.lock file and install the latest versions of the dependencies.
2. Run `uv tree --outdated --depth=1` will show what package versions are installed and what are the latest versions.
3. Run `uv run prek auto-update` to update prek hooks.

Also, Dependabot will help you to keep your dependencies up-to-date, see [dependabot.yaml](.github/dependabot.yaml).

### Adding a new service

If you need to scaffold a new service, use the [NEW_SERVICE.md](NEW_SERVICE.md) guide.
