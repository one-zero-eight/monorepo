# EWS experiments for BMP bookings

Small experiments with plain exchangelib against the real Outlook: BMP (`iu.scha@`) books room 209. They answer one question each: which EWS requests a method sends, how long it takes, and what the organizer and the room see afterwards. The results are the basis for a simpler BMP repository.

```bash
uv run -m scripts.room_booking.experiments create          # one experiment
uv run -m scripts.room_booking.experiments bulk update     # several
uv run -m scripts.room_booking.experiments all
```

Each run writes `reports/experiments/<time>-<name>/` (ignored by git, private):

| File             | Contents                                                                                                                                                                        |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ews/<capture>/` | Every EWS request and response, byte for byte, with `index.jsonl` ([capture](../../../src/room_booking/modules/bookings/ews_traffic.py)). Each request is tagged with its step. |
| `steps.jsonl`    | Each step: seconds, EWS requests by operation, observations.                                                                                                                    |
| `summary.md`     | The same as a table.                                                                                                                                                            |

Everything an experiment creates has `EXP <name> <id>` in the subject, is in free 30-minute slots of room 209, and is removed at the end; the cleanup waits until the room has nothing left. Throttling is waited out and printed (`!! Exchange throttles BMP`).

Code: [`lab.py`](lab.py) (accounts, capture, timed steps, waits), [`experiments.py`](experiments.py) (one function per experiment).

## Schedule Assistant scale and recovery

See the [January 2027 report](schedule-assistant-january-2027.md) for measurements and the separation between production reads and local tests. The scale harnesses do not write to Outlook:

- [`soak.py`](soak.py) runs the actual job worker, a disposable test Postgres database (`127.0.0.1:35432`), and the BMP HTTP contract against an in-memory Exchange stand. `--until` takes an ISO datetime with its timezone; `--counts`, `--modes` and `--period` control the run. Each finished cycle appends its timings and invariants to `--report`. The `throttle` mode answers `ErrorServerBusy` for some writes, before running them or after, and checks that the paused queue sends them again without duplicates.
- [`topology.py`](topology.py) reconstructs the scheduling topology from locally captured EWS `GetItem` responses and replays match and update planning offline, including shortening series with edited or deleted dates. Only counts go into the report.
- [`wire_update.py`](wire_update.py) sends actual `exchangelib` SOAP to a fake EWS on loopback. It checks partial success, fresh changekeys and that successful updates are not sent twice. Exact SOAP goes into `--captures`.

## Results (8 December 2026, room 209)

Times are wall-clock seconds of one step; "requests" are EWS POSTs.

### Creating

| What                                                             | Requests             | Seconds | Result                                                                                 |
| ---------------------------------------------------------------- | -------------------- | ------- | -------------------------------------------------------------------------------------- |
| `item.save(send_meeting_invitations=SEND_TO_ALL_AND_SAVE_COPY)`  | 1 `CreateItem`       | 0.3–0.6 | Item id and changekey are known; UID is not.                                           |
| `bulk_create` of 4 with invitations                              | 1 `CreateItem`       | 0.9     | 4 ids, no errors.                                                                      |
| UID of 4 items: `fetch(only_fields=["uid"])`                     | 1 `GetItem`          | 0.25    |                                                                                        |
| Copy in the room calendar                                        | —                    | 0.3–5   | Present at once or after one poll.                                                     |
| Room's response on the organizer item (attendee `response_type`) | 1 `GetItem` per poll | 1–5     | Room 209 always answers `Tentative`.                                                   |
| Response mail in the BMP inbox                                   | —                    | ~5–13   | `IPM.Schedule.Meeting.Resp.Tent`, «Your request was received and is pending approval.» |

### Reading one item

| What                                     | Requests    | Seconds |
| ---------------------------------------- | ----------- | ------- |
| `refresh()` / `fetch()`, all fields      | 1 `GetItem` | 4–5     |
| `fetch(only_fields=[...])`, a few fields | 1 `GetItem` | 0.1–0.3 |

A full `GetItem` of a meeting costs seconds. Fetch only the fields you need.

### Changing and cancelling

| What                                                                           | Requests                        | Seconds | Result                                                                                                             |
| ------------------------------------------------------------------------------ | ------------------------------- | ------- | ------------------------------------------------------------------------------------------------------------------ |
| `save(update_fields=[start, end, subject])` with the changekey from creation   | 1 `UpdateItem`                  | 0.1     | **`ErrorIrresolvableConflict`**: the room's answer changed the organizer item.                                     |
| The same after `fetch(only_fields=["changekey"])`                              | 1 `GetItem` + 1 `UpdateItem`    | 0.7     | Room moves its copy in ~1.6 s, the old time is free, it answers `Tentative` again, a second response mail arrives. |
| `cancel()` with the changekey from creation                                    | 1 `CreateItem`                  | 0.3     | **`ErrorIrresolvableConflict`**, same reason.                                                                      |
| `cancel()` with a fresh changekey                                              | 1 `CreateItem`                  | 0.5     | Room copy gone in ~1.5 s. No mail back.                                                                            |
| `delete(send_meeting_cancellations=SEND_TO_ALL_AND_SAVE_COPY)` / `bulk_delete` | 1 `DeleteItem` (for any number) | 0.4–0.9 | Works with stale changekeys. Room copies gone in 2.5–4.5 s.                                                        |

### Series

| What                                                             | Requests                     | Seconds | Result                                                             |
| ---------------------------------------------------------------- | ---------------------------- | ------- | ------------------------------------------------------------------ |
| Weekly series of 3 (`EndDatePattern`) with invitations           | 1 `CreateItem`               | 0.6     | 3 copies in the room.                                              |
| `item.occurrence(2).delete(send_meeting_cancellations=…)`        | 1 `DeleteItem`               | 0.5     | No fetch needed. Room drops it in 1.7 s; occurrences 1 and 3 stay. |
| Move occurrence 3: `occurrence(3).refresh()`, `save(start, end)` | 1 `GetItem` + 1 `UpdateItem` | 4.5     | Room moves it in 1.7 s. (The full refresh is the slow part.)       |
| Cancel the series: fresh changekey, `cancel()`                   | 1 `GetItem` + 1 `CreateItem` | 0.8     | Room drops all in ~3 s.                                            |

### Conflict

A second meeting at the same time: room 209 answers **`Decline`** («Declined: …» mail) within ~2.4 s. Its calendar keeps only the first one.

### Finding our item again

| Search on the BMP calendar                                       | Requests     | Result                                |
| ---------------------------------------------------------------- | ------------ | ------------------------------------- |
| Own extended property (`PublicStrings`, `InnoHassleOperationId`) | 1 `FindItem` | Found.                                |
| Category                                                         | 1 `FindItem` | Found.                                |
| Subject contains                                                 | 1 `FindItem` | Found.                                |
| UID                                                              | —            | exchangelib/EWS cannot filter on UID. |

The room's copy has the **extended property** (`operation_id`) but **no categories**; its subject is `Schedule Assistant IU <subject>` (the room prepends the organizer's name).

### Listing

| What                                                                       | Requests          | Seconds  | Items |
| -------------------------------------------------------------------------- | ----------------- | -------- | ----- |
| Room: CalendarView of a week                                               | 4                 | 1.0–1.2  | 37    |
| Room: free/busy of a week (`GetUserAvailability`)                          | 2                 | 0.4      | 37    |
| Room: FindItem of the whole calendar (what series cancellation does today) | 24                | 8.5–15.8 | 1105  |
| BMP: CalendarView of a week with attendees                                 | 19 (12 `GetItem`) | 15.6     | 401   |
| BMP: FindItem of all Auto items (today's `list_auto_bookings`)             | 9                 | 3.2      | 886   |

### Learning the room's answer

| Way                                                          | Requests                                      | Latency               |
| ------------------------------------------------------------ | --------------------------------------------- | --------------------- |
| Streaming subscription on the inbox (`GetStreamingEvents`)   | 1 long request                                | 5–8 s, `NewMailEvent` |
| Pull subscription (`GetEvents`)                              | 1 per poll                                    | as often as polled    |
| Poll the organizer item's attendees (`fetch` only attendees) | 1 `GetItem` per poll (for many items at once) | 1–5 s                 |

Today's inbox poller calls `GetEvents` every 50 ms: 5–6 requests per second per mailbox and process, which leads to throttling.
