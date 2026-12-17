# Booking stand

A live test stand for Schedule Assistant bookings in Outlook (Exchange at `mail.innopolis.ru`). It gives:

- **Scenarios that book, check and remove.** Create, replay, recurring and bulk operations, each one checked in the real calendars and cleaned up afterwards.
- **Independent checks.** The organizer, room and (optionally) a second mailbox are read through separate EWS sessions, by UID and exact time, not through the code under test.
- **The full Outlook traffic.** Every EWS request and response is saved byte for byte, both by the stand and, if enabled, by a room-booking service.
- **Outlook Web App in a browser.** `run --show` follows a scenario in visible OWA windows, with captions and pauses; signed-in OWA sessions of both accounts are also available for any Playwright browser. No password is typed into a browser.

There is no test Exchange: the stand writes to the **production** mailboxes and rooms. Everything it creates is short, marked, journaled before sending and removed at the end.

## Contents

- [In one minute](#in-one-minute)
- [Where the code is](#where-the-code-is)
- [Requirements](#requirements)
- [Running scenarios](#running-scenarios)
- [Scenarios](#scenarios)
- [How a booking is checked](#how-a-booking-is-checked)
- [Watching a run: `--show`](#watching-a-run---show)
- [How bookings are sent](#how-bookings-are-sent)
- [Run directory](#run-directory)
- [EWS traffic capture](#ews-traffic-capture)
- [Outlook Web App in a browser](#outlook-web-app-in-a-browser)
- [Safety and cleanup](#safety-and-cleanup)
- [Throttling](#throttling)
- [What the runs showed](#what-the-runs-showed)
- [Tests](#tests)
- [Known limitations](#known-limitations)

## In one minute

```bash
uv run --script scripts/room_booking/stand/__main__.py run single --execute   # one scenario
uv run --script scripts/room_booking/stand/__main__.py run all --execute      # all of them, one after another
uv run --script scripts/room_booking/stand/__main__.py run recurring --show --execute   # the same in visible OWA windows
uv run --script scripts/room_booking/stand/__main__.py traffic                # what was sent to Outlook
```

1. The stand finds the earliest free window of the room (default `209`) on a 30-minute grid between 07:00 and 22:00 MSK, at least 30 minutes from now.
2. It writes the planned bookings to a private journal, then books them through the BMP code (`iu.scha@`) — the same code that Schedule Assistant uses.
3. It polls the organizer and room calendars (and the observer's, with `--observer`) until they show the expected state, or fails after `--timeout`.
4. It cancels, replays… depending on the scenario, and checks again.
5. Whatever happens, it then cancels anything left directly through EWS and checks that nothing remains.
6. Exit code `0` means the scenario passed **and** the cleanup was verified.

## Where the code is

| File                                                                                                            | What it does                                                                    |
| --------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| [`__main__.py`](__main__.py)                                                                                    | CLI: `run`, `cleanup`, `traffic`, `owa-state`.                                  |
| [`scenarios.py`](scenarios.py)                                                                                  | The scenarios, planning, writes through a driver, `Verifier` (checks, cleanup). |
| [`exchange.py`](exchange.py)                                                                                    | Independent EWS reads of organizer, room and observer; window search; cleanup.  |
| [`run.py`](run.py)                                                                                              | Run directory: `journal.json` (state) and `events.jsonl` (history).             |
| [`driver.py`](driver.py)                                                                                        | How bookings are sent: the BMP repository in this process.                      |
| [`browser.py`](browser.py)                                                                                      | `--show`: visible OWA windows, captions, pauses, screenshots.                   |
| [`traffic.py`](traffic.py)                                                                                      | Listing of captured EWS requests.                                               |
| [`owa.py`](owa.py)                                                                                              | OWA sign-in and Playwright storage state.                                       |
| [`playwright-cli.json`](playwright-cli.json)                                                                    | Browser settings that make OWA serve its full version.                          |
| [`src/room_booking/modules/bookings/ews_traffic.py`](../../../src/room_booking/modules/bookings/ews_traffic.py) | The EWS traffic capture, also used by the room-booking service.                 |
| [`tests/room_booking/test_ews_traffic.py`](../../../tests/room_booking/test_ews_traffic.py)                     | Tests of the capture against a local fake EWS server.                           |

Related older tools: [`diagnose_outlook.py`](../../schedule_assistant/diagnose_outlook.py) (read-only comparison of BMP and room calendars; the stand reuses its `calendar_records`) and [`validate_outlook_live.py`](../../schedule_assistant/validate_outlook_live.py) (earlier one-off experiments in room 209).

## Requirements

- `settings.yaml` with `room_booking_service.exchange` (the `bmp` account and the main `innohassle@` account). The stand reads credentials only from there.
- Network access to `https://mail.innopolis.ru`.
- No databases: the stand does not use Schedule Assistant's database or test infrastructure.
- For `--show`: Google Chrome (`google-chrome`; Playwright drives it as `channel="chrome"`, nothing is downloaded) and a desktop session. The CLI declares its own PEP 723 script dependencies, including Playwright; `uv run --script` installs them in an isolated environment. Playwright is not a project or API-image dependency.
- For manual browsing with `playwright-cli`: Node.js (`npx`).

## Running scenarios

```bash
uv run --script scripts/room_booking/stand/__main__.py run <scenario|all> --execute [options]
```

`--execute` is required: it confirms writing to the real Outlook.

| Option             | Default                 | Meaning                                                                                    |
| ------------------ | ----------------------- | ------------------------------------------------------------------------------------------ |
| `--room`           | `209`                   | Room id from [`rooms.yaml`](../../../src/room_booking/rooms.yaml).                         |
| `--observer`       | off                     | Also invite the room-booking service mailbox (`exchange.username`) and check its calendar. |
| `--slot-minutes`   | `5`, with `--show` `30` | Length of one booking. A 5-minute event is a few pixels high in the OWA day view.          |
| `--count`          | `4`                     | Bookings in `bulk` and `bulk-delete`.                                                      |
| `--timeout`        | `180`                   | Seconds to wait for each expected state in Outlook.                                        |
| `--not-before`     | now + 30 min            | Earliest start, with a timezone, e.g. `2026-12-09T07:00:00+03:00`.                         |
| `--room-responses` | `Accept,Tentative`      | Room responses that count as booked. `Decline` always fails.                               |
| `--show`           | off                     | Follow the run in visible OWA windows, see [below](#watching-a-run---show).                |
| `--pause-ms`       | `4000`                  | With `--show`: pause after every caption.                                                  |
| `--final-pause-ms` | `10000`                 | With `--show`: pause before the windows close.                                             |

`all` runs every scenario, each in its own run directory.

## Scenarios

| Scenario      | What it does                                                                                                                      |
| ------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| `single`      | Create one booking → present → cancel the series → absent.                                                                        |
| `replay`      | Create → send the same operation again: same UID and item id, still one copy → cancel → absent.                                   |
| `recurring`   | Weekly, two occurrences → both present → cancel the first occurrence → it is gone, the second stays → cancel the series → absent. |
| `bulk`        | Create `--count` bookings in one batch → all present → cancel each series one by one, as Schedule Assistant does → all absent.    |
| `bulk-delete` | Create `--count` in one batch → all present → one `POST /bmp/bookings/delete` with all of them (one `DeleteItem`) → all absent.   |

Every booking is created through `BmpRepository.create`, the code behind `POST /bmp/bookings` that Schedule Assistant calls, with a durable `operation_id` (`booking-stand.<run>.<n>`). Cancellations go through `BmpRepository.delete` (`POST /bmp/bookings/delete`).

## How a booking is checked

The checks use their own EWS sessions (BMP credentials for the organizer and room calendars, the main account's for the observer) and do not call the booking code.

For one booking at one exact time:

| Value                | How                                                                                                |
| -------------------- | -------------------------------------------------------------------------------------------------- |
| `organizer`          | Copies in the BMP calendar view with the booking's UID, exactly this start and end, not cancelled. |
| `room`               | The same in the room's calendar.                                                                   |
| `room_response`      | The room attendee's response on the organizer item.                                                |
| `organizer_subjects` | Must be exactly `Auto: <title>`.                                                                   |
| `observer`           | With `--observer`: the observer's active copies; `observer_cancelled` counts cancelled ones.       |

**Present** means organizer `1`, room `1`, the response in `--room-responses`, the subject as expected, observer `1` (if enabled). **Absent** means `0` in all of them. A `Decline` fails immediately.

The stand polls every 5 seconds until the state is reached or `--timeout` passes. Each poll is an `observed` event in `events.jsonl`; the console shows only changes.

Before each create, the stand checks again that the room has no other meeting in the window. The BMP calendar itself is not checked for overlaps: BMP organizes meetings in many rooms at once.

## Watching a run: `--show`

```bash
uv run --script scripts/room_booking/stand/__main__.py run all --show --execute
uv run --script scripts/room_booking/stand/__main__.py run single --show --observer --pause-ms 2000 --execute
```

Chrome windows open before anything is written (a missing browser stops the run there) and stay open for all scenarios of the run:

| Window                                      | Where                   | What it shows                                                                                                                                                                  |
| ------------------------------------------- | ----------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Organizer (`iu.scha@`)                      | top monitor, left half  | The booking itself, opened by its item id: subject, time, attendees and the room's response («Под вопросом» = `Tentative`). After a cancellation OWA says «Элемент не найден». |
| Room                                        | top monitor, right half | The room's calendar for the day of the booking (BMP opens the room mailbox), scrolled to it.                                                                                   |
| Observer (`innohassle@`), with `--observer` | bottom monitor          | Its copy of the booking, found through EWS by UID and time. After a cancellation: «Canceled: …», «The event was canceled».                                                     |

- Before every action a caption says what is about to happen (`[4] Создаём одним пакетом: b1`); after every check the windows reload, the booking is outlined in red, and the caption states what EWS confirmed (`[5] b1 08.12 07:00–07:30: создана. Проверено по EWS: организатор 1, аудитория 1, ответ аудитории Tentative`). Each caption waits `--pause-ms`, the last one `--final-pause-ms`. The same lines are printed to the console with `▶`.
- Every checked state is also saved as screenshots: `screens/<step>-organizer.png`, `-room.png`, `-observer.png` in the run directory.
- The organizer and observer windows show the booking, not their calendar view: OWA of those shared mailboxes shows the room calendars selected by whoever uses it, not the mailbox's own calendar, and changing that selection would change their saved setting.
- The half-screen windows are zoomed to 80 % (OWA needs about 1200 CSS pixels). Window positions assume two 1920×1080 monitors, one above the other; on a Wayland desktop Chrome runs through XWayland so that positions apply.
- The windows only display. Every fact still comes from the EWS checks; if a window fails (closed by hand, OWA too slow), the run records `viewer_error` in `events.jsonl` and goes on.
- OWA ignores a date in the URL and always opens today, so the room window picks the day in the mini calendar by its label (`15 декабря 2026 г.`). This relies on BMP's OWA being in Russian; the OWA language is a mailbox setting, not a browser one (the observer's is English).

## How bookings are sent

```mermaid
flowchart LR
    subgraph stand [stand process]
        S[scenario] --> D[driver: BmpRepository]
        S --> V[Verifier: independent reads]
    end
    D --> EWS[(Exchange EWS)]
    V --> EWS
```

The driver ([`driver.py`](driver.py)) runs the room-booking BMP repository in the stand process: the same code that serves `/bmp/*`, which Schedule Assistant calls. The HTTP layer between Schedule Assistant and room-booking is not exercised. All Outlook traffic, writes and checks, is saved in the run directory.

## Run directory

Each scenario gets `reports/booking-stand/<time>-<scenario>-<run id>/` (ignored by git, private: `0700`/`0600`):

| File             | Contents                                                                                                                                                                                                          |
| ---------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `journal.json`   | Current state: run id, room, observer, every planned booking with its operation id, UID, item id, `creation_started`, `cleaned`; `passed`, `cleaned`, warnings. Written atomically before every write to Outlook. |
| `events.jsonl`   | Every step: plan, intents, results, each `observed` poll, cleanup.                                                                                                                                                |
| `ews/<capture>/` | EWS traffic of this run (see below). `cleanup` adds another capture directory.                                                                                                                                    |
| `screens/`       | With `--show`: screenshots of every checked state, per window.                                                                                                                                                    |
| `traceback.txt`  | Only if the scenario failed.                                                                                                                                                                                      |

Every subject of a run contains `TEST booking-stand <run id>`, every booking also its operation id.

## EWS traffic capture

[`ews_traffic.py`](../../../src/room_booking/modules/bookings/ews_traffic.py) uses exchangelib's own logging. For every POST, exchangelib logs the metadata on `exchangelib.util` and the exact request and response bodies on `exchangelib.util.xml`, both at `DEBUG`. The capture pairs the two records of one POST (same thread) and writes:

```text
<root>/<UTC time>-<label>-<pid>/
    index.jsonl                         one JSON line per POST, in order
    000017-CreateItem.request.xml       exact request body
    000017-CreateItem.response.xml      exact response body (also non-XML, e.g. an HTML 401 page)
    000042-error.txt                    a POST that failed without a response (connection error)
```

- Bodies are saved **unchanged**, including mailbox contents. Only the `Authorization` header in `index.jsonl` is replaced with `<redacted>` (Basic auth is the password). Directories are `0700`, files `0600`.
- `DEBUG` records of `exchangelib.util` do not reach the console; `INFO` and above still do.
- Streaming responses (`GetStreamingEvents`) are recorded as `[STREAMING]`; neither the stand nor room-booking uses them.

`index.jsonl` fields:

| Field                                 | Meaning                                                                                                                                                                        |
| ------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `seq`, `at`, `thread`                 | Order, UTC time of the response, thread.                                                                                                                                       |
| `tag`                                 | Which step sent it: `driver:create`, `driver:cancel-series`, `driver:bulk-delete`, `verify:<label>`, `precheck`, `find-window`, `cleanup`. `null` in the room-booking service. |
| `operation`                           | SOAP operation from the request body (`CreateItem`, `FindItem`, `GetEvents`…).                                                                                                 |
| `url`, `status_code`, `response_time` | HTTP level.                                                                                                                                                                    |
| `request_emails`                      | Mailboxes in the request (target mailbox of delegate access, attendees).                                                                                                       |
| `request_headers`, `response_headers` | HTTP headers.                                                                                                                                                                  |
| `response_classes`, `response_codes`  | `ResponseClass` and `ResponseCode` of every message, including SOAP faults (`ErrorServerBusy`).                                                                                |
| `back_off_ms`                         | Throttling back-off requested by the server.                                                                                                                                   |
| `request_file`, `response_file`       | The body files.                                                                                                                                                                |

Reading:

```bash
uv run --script scripts/room_booking/stand/__main__.py traffic                         # every run
uv run --script scripts/room_booking/stand/__main__.py traffic reports/booking-stand/<run> --operation CreateItem
uv run --script scripts/room_booking/stand/__main__.py traffic <dir> --tag driver:     # only writes of the code under test
uv run --script scripts/room_booking/stand/__main__.py traffic <dir> --polling         # including GetEvents
xmllint --format reports/booking-stand/<run>/ews/<capture>/000017-CreateItem.request.xml
jq -c 'select(.response_codes != ["NoError"])' reports/booking-stand/*/ews/*/index.jsonl   # every error
```

Note: an EWS cancellation is a `CreateItem` with `CancelCalendarItem` inside; an invitation sent for an existing draft is an `UpdateItem`.

### In the room-booking service

Set `room_booking_service.exchange.traffic_dir` (see [`settings.schema.yaml`](../../../settings.schema.yaml)). On start the service logs a warning with the capture directory and captures everything until shutdown, including the inbox poller of `innohassle@` (5–6 `GetEvents` per second). Use it only on local stands: the files contain mailbox contents.

## Outlook Web App in a browser

For watching a scenario, use `run --show` (above). For looking around by hand, `owa-state` signs in through the OWA form with credentials from `settings.yaml` and saves the session cookies as a Playwright storage state. The password never goes into the browser or a command line.

| Account    | Mailbox                      | What to look at                                                                                                                             |
| ---------- | ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `bmp`      | `iu.scha@` (organizer)       | Calendar (`Auto: …` items), room calendars under «Другие календари», room responses in Inbox (`Tentative: …`), cancellations in Sent Items. |
| `observer` | `innohassle@` (room-booking) | Invitations, updates and cancellations from `--observer` runs; the attendee's calendar copy.                                                |

```bash
uv run --script scripts/room_booking/stand/__main__.py owa-state bmp        # → reports/booking-stand/owa-bmp.json
uv run --script scripts/room_booking/stand/__main__.py owa-state observer   # → reports/booking-stand/owa-observer.json

PW="npx -y @playwright/cli@latest"
CONFIG=scripts/room_booking/stand/playwright-cli.json
$PW -s=owa-bmp open --config=$CONFIG
$PW -s=owa-bmp state-load reports/booking-stand/owa-bmp.json
$PW -s=owa-bmp goto 'https://mail.innopolis.ru/owa/#path=/calendar'
$PW -s=owa-bmp screenshot --filename=/tmp/owa-bmp.png
$PW -s=owa-bmp snapshot                                   # accessibility tree with element refs

$PW -s=owa-observer open --config=$CONFIG                 # the second account, in parallel
$PW -s=owa-observer state-load reports/booking-stand/owa-observer.json
$PW -s=owa-observer goto 'https://mail.innopolis.ru/owa/#path=/mail'
```

- Without [`playwright-cli.json`](playwright-cli.json) OWA serves its **light** version: it chooses by the browser's user agent, and headless Chromium says `HeadlessChrome`. The light version is plain HTML and also usable; the config sets an ordinary Chrome user agent, the viewport and the Russian locale.
- The `innohassle@` mailbox is large (tens of thousands of Inbox messages): OWA shows «Still working on it…» for up to half a minute before the first screen.
- A room's «pending approval» answer in the Inbox is the `Tentative` response in Exchange.
- Add `--headed` to `open` to watch the window.
- Sessions expire like normal OWA sessions; run `owa-state` again and `state-load` the new file.
- A session leaves `.playwright-cli/` (snapshots) in the current directory; it is ignored by git.

## Safety and cleanup

- **Journal first.** Every booking is written to `journal.json` with `creation_started` before anything is sent, and its UID and item id as soon as Exchange returns them.
- **Small and marked.** 5-minute bookings in a window the room has free; subject `Auto: TEST booking-stand <run id> #<n> <operation id>`; the operation id also in the extended property `InnoHassleOperationId`, as for every BMP booking.
- **Cleanup always runs**, also after a failed scenario. For every started booking it finds the organizer item by its operation id (one `FindItem` on the extended property), checks that it is unmistakably the stand's (run marker and operation id in the subject, organizer BMP, attendees only the room and the observer), cancels it directly through EWS with invitations to attendees, and then waits until the organizer and room calendars (and the observer's) show nothing at every occurrence. With `--observer` it also moves the run's messages and cancelled copies in the observer's mailbox to Deleted Items.
- **If a run was interrupted** or its cleanup was blocked (`cleaned: false`):

  ```bash
  uv run --script scripts/room_booking/stand/__main__.py cleanup reports/booking-stand/<run> --execute
  ```

  It never writes through the code under test. Anything that fails the safety check is left alone and reported: cancel it by hand in OWA.

- Left as evidence: room responses in the BMP Inbox, sent invitations and cancellations, deleted organizer items in Deleted Items.

## Throttling

Exchange throttles per account. When the budget is exhausted, every request gets a SOAP fault `ErrorServerBusy` with `BackOffMilliseconds` (about 5 minutes was observed) — visible in `index.jsonl` as `response_codes` and `back_off_ms`.

- Each inbox poller sends `GetEvents` in a loop with a 50 ms pause: about 5–6 requests per second **per mailbox per process**. Room-booking runs one for `innohassle@`; BMP has none since the rewrite. A local room-booking adds another one for `innohassle@`; the stand itself runs none.
- The stand's own reads and cleanup use `FaultTolerance(max_wait=900)`: they wait out the back-off and retry (a throttled request was not executed, so this is safe).
- The code under test keeps its production policy (`FailFast`): a throttled create or cancel fails the scenario, exactly as it would in production. The cleanup then still finishes.
- Run one stand at a time, and stop a local room-booking you do not need.

## What the runs showed

First runs in room 209 (8 December 2026), with the earlier BMP code:

- **Room 209 answers `Tentative`, never `Accept`.** Its copy is in the room calendar right away (`Schedule Assistant IU Auto: …`: the room prepends the organizer's name to the subject). Hence the default `--room-responses Accept,Tentative`. The BMP Inbox shows the same for other rooms: mostly `Tentative`, some `Accepted`, sometimes `Отклонено`.
- **Times**: one booking is present in about 7–11 s after the create call starts; a batch of 4 in 40–67 s.
- **Series cancellation returns `cancelling`** (organizer absent, room still present); the room copy disappears within seconds, which the stand verifies. Occurrence cancellation returned `cancelled` right away.
- **Series cancellation reads the whole room calendar.** `_read_room_presence` with `scope=series` lists every item of the room's calendar to find the UID. One series cancellation in room 209 took 31 EWS requests (14 `FindItem` pages of the room calendar, 13 `GetItem`) and 13–18 s.
- **`edit`**: after `UpdateItem` the room moved its copy to the new time and the old time became free; `update_booking` saw the new room response.
- **`replay`**: the same operation id returned the same UID and item id; no second copy.
- **`--observer`**: the observer received the invitation and got a copy in its calendar; after the cancellation the copy was marked cancelled.
- **Throttling**: running a local room-booking next to production plus the stand led to `ErrorServerBusy` with a 296 s back-off in the middle of the `bulk` scenario; see [Throttling](#throttling).

Runs after the rewrite of the BMP repository (same day): all five scenarios passed and were cleaned up. Creating one booking is one `CreateItem` and one `GetItem`, about 1.3 s; a replay is one `FindItem`, 0.4 s; the room's copy is there by the first check. Cancellation is one `DeleteItem`, no reads of the room calendar.

## Tests

```bash
uv run -m pytest tests/room_booking/test_ews_traffic.py
```

The tests run real exchangelib requests against a local fake EWS server and check that the capture saves exact bodies, redacts the password, indexes SOAP faults with their back-off, keeps non-XML error pages, and creates private files.

The scenarios themselves are live and are not part of pytest: tests must not call external services.

## Known limitations

- **Production only.** There is no test Exchange. Test bookings are briefly visible in the room's calendar and on the room-booking site.
- **One room per run** (`--room`). The window search checks only that room, on a 30-minute grid between 07:00 and 22:00 MSK, up to 7 days ahead.
- **The observer is the production room-booking mailbox** (`innohassle@`). Its inbox poller and the EWS callback see the test invitations. `--observer` is therefore opt-in.
- **Connection failures without a response** are saved only as exchangelib's error message (`*-error.txt`), with the request body as a Python bytes literal.
