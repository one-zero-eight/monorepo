# Printers

The [FastAPI service](app.py) prepares documents, converts office files through unoserver, submits print jobs to CUPS, and retrieves scans over eSCL. The [Telegram bot](../printers_bot/) uses the API to manage print and scan dialogs. The API loads the CPU auto-crop model and connects to CUPS at startup.

## Technologies

- **API:** Python 3.14, [FastAPI](https://fastapi.tiangolo.com/) and [Pydantic](https://docs.pydantic.dev/).
- **Telegram bot:** [aiogram](https://docs.aiogram.dev/) with PyMongo for conversation state.
- **Storage:** MongoDB for user roles and bot sessions, with [Beanie](https://beanie-odm.dev/) for API documents.
- **Printing and scanning:** [CUPS](https://openprinting.github.io/cups/) via `pycups` for print jobs, HTTP for printer status checks, and eSCL for scans.
- **Document processing:** LibreOffice via [unoserver](https://github.com/unoconv/unoserver) for conversion, PyMuPDF and pypdf for PDFs.
- **Auto-crop:** DocAligner with [ONNX Runtime](https://onnxruntime.ai/) on CPU and NumPy for image processing.

## Run locally

Follow the [monorepo setup](../../README.md#set-up-for-development). Run all commands below from the repository root. On Debian or Ubuntu, install `libcups2-dev` before `uv sync` to build `pycups`.

```bash
uv run scripts/prepare.py --printers
docker compose up --wait mongodb
uv run scripts/printers/download_auto_crop_model.py
```

Use a development token from [BotFather](https://t.me/BotFather). The setup script writes it only to `printers_bot_service.bot_token` in `settings.yaml`. For API calls, configure the bot's [service credentials](../../AUTH.md#local-development) with the `printers/bot` scope. See the [example](../../settings.example.yaml) and [schema](../../settings.schema.yaml).

For a host process, use a local CUPS server or set `printers_service.cups_server` and `cups_port` to a reachable server. For office conversion, `unoserver_server` and `unoserver_port` default to `127.0.0.1:2003`. The Compose equipment containers have no published host ports. To use those containers, run the API in [Compose](#docker-compose) too.

```bash
uv run -m src.printers --reload
# In a separate terminal, after the API starts
uv run -m src.printers_bot
```

Open [Swagger UI](http://localhost:8028/docs) and select **Authorize** for protected requests. The bot uses long polling and `printers_bot_service.printers_integration.api_url` (`http://127.0.0.1:8028` in the example). Run only one bot per token and restart it manually after changes.

## Configure equipment

Set these fields under [printers_service](config_schema.py) in `settings.yaml`:

| Field | What to configure |
| --- | --- |
| `printers_list` | Each printer needs a `display_name`, an existing CUPS queue name in `cups_name`, and an `ipp` address including the port, e.g. `192.0.2.10:631`. |
| `scanners_list` | Each scanner needs a `display_name`, a unique `name`, and an `escl` base URL, e.g. `https://192.0.2.10/eSCL`. |
| `cups_user`, `cups_password` | Credentials for CUPS if required. The default CUPS port is `631`. |
| `temp_dir` | Writable directory for prepared files and scans, default `tmp/printers`. |

Use **one API worker**. Job state and temporary file references belong to the running process. Files expire after six hours and can disappear earlier on restart or reload. If a dialog refers to an expired file, upload the document or scan again.

### Auto-crop

The [model downloader](../../scripts/printers/download_auto_crop_model.py) verifies the SHA-256 checksum of the DocAligner FastViT-SA24 ONNX model. If you change `auto_crop_model_path`, pass the same path to the downloader and `--model` to the CLI. To test cropping on an existing file without a scanner:

```bash
uv run -m src.printers.modules.scanning.tools.auto_crop scan.pdf -o cropped.pdf --debug
```

## Docker Compose

The [Printers API image](../../printers.Dockerfile) includes the model and CUPS libraries. The bot uses the [general image](../../api.Dockerfile). The [local Compose file](../../docker-compose.yaml) mounts `settings.yaml`. Set `printers_service.cups_server` to `printers-cups`, `printers_service.unoserver_server` to `printers-unoserver`, and `printers_bot_service.printers_integration.api_url` to `http://printers-api:8000`. Use an Accounts URL reachable from each container.

```bash
# Start equipment first. Configure the CUPS queues before printing.
docker compose --profile printers-equipment up --wait printers-cups printers-unoserver
docker compose exec printers-cups lpstat -p

# Stop any local bot using this token before starting the container.
docker compose --profile telegram-bots up --build --wait printers-api printers-bot
docker compose logs -f printers-api printers-bot
```

The `printers_cups` volume holds CUPS configuration. Back it up separately from MongoDB.

## Data and backups

The API uses the database named in `printers_service.mongo.uri`, defaulting to `printers` if the URI has no database name. The [bot](../printers_bot/config_schema.py) uses `printers_bot_service.mongo.uri` with `fsm_database_name` (default `db`) and `fsm_collection_name` (default `aiogram_fsm`). Check both settings before moving or restoring data. Existing installations may use a single database for both.

Follow the [MongoDB dump and restore instructions](../../DATABASE.md#mongodb) for each distinct database, substituting its configured name for `clubs`. Stop both writers before a consistent dump or restore. The restore example uses `--drop`, which replaces collections in the dump. Printers has no migration command.

## One-off Telegram messages

These commands use the configured Printers bot token and optional `proxy_url`. They preview by default. **Add `--execute` to send.**

```bash
uv run -m scripts.printers.send_one_message --chat-id 12345 --message-text 'Printer maintenance today'
uv run -m scripts.printers.mailing_list --chat-id @one_zero_eight --message-id 42 \
  --mailing-list-path /private/recipients.txt --already-sent-path /private/post-42.txt
```

The [mailing script](../../scripts/printers/mailing_list.py) forwards a post from the source chat. Use one numeric recipient ID per line. Keep both files outside Git. Reuse the checkpoint to retry failures without resending successful deliveries; use a new file for each new post. `--delay` defaults to 0.5 seconds.

## Tests

Start the [shared test infrastructure](../../TESTING.md), then run `uv run -m pytest tests/printers/ tests/printers_bot/`. The tests mock external equipment and Telegram.
