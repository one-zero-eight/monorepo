# InNoHassle Monorepo

## About

This monorepo contains the backend services and Telegram bots for the InNoHassle ecosystem. The APIs are FastAPI ASGI applications, and the bots use aiogram.

- Schedule - aggregate university schedules, personalize favorites, and export ICS calendars at [innohassle.ru/schedule](https://innohassle.ru/schedule).
- Room booking - view and manage room bookings at innohassle.ru via integration with Microsoft Outlook.
- Maps - hosting Innopolis University maps to view them on innohassle.ru.
- Printers - PDF preparation, CUPS printing, eSCL scanning and auto-crop, with a separate Telegram bot.
- Music Room - booking the music room, schedule calendars, and its separate Telegram bot.
- Clubs service - Innopolis University student clubs management system to view clubs, add new clubs, and edit their descriptions and logos.
- Events - explore university events, check in, and create new events.
- Forms - managing Yandex Forms links and generating signed prefilled URLs for authenticated users.
- Schedule Assistant - build and manage academic schedules, validate placement issues.
- Timer - timers for exams, hackathons, pomodoro.
- Student Affairs - omnidesk authentication via SSO for Student Affairs department to issue tickets.
- Table Tennis - leaderboard and queue for the [Innopolis University table tennis club](https://innohassle.ru/clubs/inno-table-tennis).
- When2Meet - meeting availability planner for the InNoHassle ecosystem.
- Board Games - browse the catalogue and book board games.
- Guard - gating access to Google Spreadsheets by requiring InNoHassle Accounts authentication before adding users.

### Technologies

- [Python 3.14](https://www.python.org/downloads/) & [uv](https://docs.astral.sh/uv/)
- [FastAPI](https://fastapi.tiangolo.com/)
- Telegram bots: [aiogram](https://docs.aiogram.dev/) & [aiogram-dialog](https://aiogram-dialog.readthedocs.io/)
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
5. Create `settings.yaml`, then follow [AUTH.md](AUTH.md) for authentication setup:
   ```bash
   uv run scripts/prepare.py
   ```

### Run a service

Run the commands in each row from top to bottom at the repository root. Skip **Once** steps after setup.

| Service | How to Start | Swagger UI |
| --- | --- | --- |
| **[Schedule](src/schedule/)** | `uv run -m src.migrations schedule`<br>`uv run -m src.schedule --reload` | [localhost:8024](http://localhost:8024/docs) |
| **[Room Booking](src/room_booking/)** | **Once:** Configure Exchange credentials in `room_booking_service.exchange`.<br><br>`uv run -m src.room_booking --reload` | [localhost:8008](http://localhost:8008/docs) |
| **[Maps](src/maps/)** | `uv run -m src.maps --reload` | [localhost:8009](http://localhost:8009/docs) |
| **[Printers](src/printers/)** | **Once:** `uv run scripts/prepare.py --printers`<br>**Once:** `uv run scripts/printers/download_auto_crop_model.py`<br><br>`uv run -m src.printers --reload` | [localhost:8028](http://localhost:8028/docs) |
| **[Printers bot](src/printers_bot/)** | `uv run -m src.printers_bot` | — |
| **[Music Room](src/music_room/)** | **Once:** `uv run scripts/prepare.py --music-room`<br>**Once:** `docker compose exec postgres createdb -U postgres music_room`<br><br>`uv run -m src.migrations music_room`<br>`uv run -m src.music_room --reload` | [localhost:8026](http://localhost:8026/docs) |
| **[Music Room bot](src/music_room_bot/)** | `uv run -m src.music_room_bot` | — |
| **[Clubs](src/clubs/)** | `uv run -m src.migrations clubs`<br>`uv run -m src.clubs --reload` | [localhost:8014](http://localhost:8014/docs) |
| **[Events](src/events/)** | **Once:** Configure `events_service.accounts.api_key` for [Clubs integration](#local-authentication).<br><br>`uv run -m src.migrations events`<br>`uv run -m src.events --reload` | [localhost:8021](http://localhost:8021/docs) |
| **[Forms](src/forms/)** | `uv run -m src.migrations forms`<br>`uv run -m src.forms --reload` | [localhost:8017](http://localhost:8017/docs) |
| **[Schedule Assistant](src/schedule_assistant/)** | **Once:** `docker compose exec postgres createdb -U postgres schedule_assistant`<br><br>`uv run -m src.migrations schedule_assistant`<br>`uv run -m src.schedule_assistant --reload` | [localhost:8012](http://localhost:8012/docs) |
| **[Timer](src/timer/)** | **Once:** `docker compose exec postgres createdb -U postgres timer`<br><br>`uv run -m src.migrations timer`<br>`uv run -m src.timer --reload` | [localhost:8025](http://localhost:8025/docs) |
| **[Student Affairs](src/student_affairs/)** | **Once:** Set `student_affairs_service.omnidesk.jwt_marker` in `settings.yaml`.<br><br>`uv run -m src.student_affairs --reload` | [localhost:8015](http://localhost:8015/docs) |
| **[Table Tennis](src/tabletennis/)** | `uv run -m src.migrations tabletennis`<br>`uv run -m src.tabletennis --reload` | [localhost:8023](http://localhost:8023/docs) |
| **[When2Meet](src/when2meet/)** | `uv run -m src.migrations when2meet`<br>`uv run -m src.when2meet --reload` | [localhost:8020](http://localhost:8020/docs) |
| **[Board Games](src/board_games/)** | `uv run -m src.migrations board_games`<br>`uv run -m src.board_games --reload` | [localhost:8016](http://localhost:8016/docs) |
| **[Guard](src/guard/)** | **Once:** Save Google credentials as `service_account.json`.<br><br>`uv run -m src.migrations guard`<br>`uv run -m src.guard --reload` | [localhost:8013](http://localhost:8013/docs) |

> [!TIP]
> Edit `settings.yaml` according to your needs, you can view schema in
> [settings.schema.yaml](settings.schema.yaml)

### Local authentication

The example uses local Accounts at `http://127.0.0.1:8002` and disables optional integrations.
To use official Accounts, omit `accounts.api_url` for the process you are running.

For example, to test local Clubs with official Accounts, sign in and call
`POST /dev/internal-token?aud=clubs` in [Accounts Swagger](https://api.innohassle.ru/accounts/v0/docs).
Paste the returned JWT into **Authorize** in the local Clubs Swagger. No API key is needed.

```yaml
environment: development
clubs_service: {}
events_service:
  accounts:
    api_key: inh_svc_dev_... # Scopes: accounts/read-users, clubs/s2s.
  clubs_integration:
    api_url: http://127.0.0.1:8014 # Omit for production Clubs.
```

A development key can access only its owner's data. For unrestricted local service calls,
use a [local signing key and a local token](AUTH.md#offlinemanual-tokens).

### IDE setup

<details>
<summary>VS Code</summary>

Open **Run and Debug** in the sidebar, select a [launch configuration](.vscode/launch.json) from the dropdown, and press **F5** to debug or **Ctrl+F5** to run without debugging.

**Set up VS Code extensions**

Go to Extensions and install the following plugins (recommendations in [.vscode/extensions.json](.vscode/extensions.json)):
- Python (by Microsoft)
- Ruff (by Charlie Marsh)
- ty (by astral-sh)

If you use **ty**, disable other Python type checkers in VS Code settings:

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

Select a [run configuration](.idea/runConfigurations/) in the top-right toolbar and click **Run** or **Debug**. To [create a configuration](https://www.jetbrains.com/help/pycharm/run-debug-configuration.html#createExplicitly), choose **Python → Module name**, enter the module from the table (for example, `src.clubs`), and set the working directory to the repository root. Add `--reload` for APIs only.

**Set up PyCharm plugins**

1. Ruff ([plugin](https://plugins.jetbrains.com/plugin/20574-ruff)).
   It will lint and format your code. Make sure to enable `Use ruff format` option in plugin settings.
2. Pydantic ([plugin](https://plugins.jetbrains.com/plugin/12861-pydantic)). It will fix PyCharm issues with
   type-hinting.
3. Conventional commits ([plugin](https://plugins.jetbrains.com/plugin/13389-conventional-commit)). It will help you
   to write [conventional commits](https://www.conventionalcommits.org/en/v1.0.0/).

</details>

### Testing

Testing guidelines, infrastructure details, and common pytest commands are documented in [TESTING.md](./TESTING.md).

```bash
# Start the test infrastructure. It stops automatically after one hour of inactivity.
docker compose -f docker-compose.test.yaml up --wait

# Run all tests
uv run -m pytest

# Run selected suites
uv run -m pytest tests/clubs/ tests/when2meet/

# Rerun the last failed tests in the Clubs suite
uv run -m pytest tests/clubs/ --lf
```

### Databases

See [DATABASE.md](DATABASE.md) for MongoDB and PostgreSQL connection settings, [migrations](DATABASE.md#migrations), and [backup and restore instructions](DATABASE.md#dump-and-restore).

### How to update dependencies

1. Run `uv sync --upgrade` to update uv.lock file and install the latest versions of the dependencies.
2. Run `uv tree --outdated --depth=1` will show what package versions are installed and what are the latest versions.
3. Run `uv run prek auto-update` to update prek hooks.

Also, Dependabot will help you to keep your dependencies up-to-date, see [dependabot.yaml](.github/dependabot.yaml).

### Adding a new service

If you need to scaffold a new service, use the [NEW_SERVICE.md](NEW_SERVICE.md) guide.
