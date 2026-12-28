# Authentication

Angie exchanges sessions and API keys through [Accounts](https://github.com/one-zero-eight/accounts#authentication).
Services verify the resulting Ed25519 JWT locally: signature, key ID, issuer, exact audience, expiry and signed
`typ` (`user`, `service` or `tv`). An invalid token returns 401, insufficient access 403, and unavailable
verification keys during rotation 503. Services never trust actor headers or accept legacy RS256 tokens.

## Adding service authentication

Start one Accounts client per application. Use the `root_settings` and `settings` already loaded by the service.

```python
from contextlib import asynccontextmanager

from fastapi import FastAPI

from src.accounts_runtime import accounts_lifespan
from src.events.config import root_settings, settings
from src.logging_ import logger


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with accounts_lifespan(
        app,
        service_name="events",
        environment=root_settings.environment,
        api_url=settings.accounts.api_url,
        api_key=settings.accounts.api_key,
        local_signing_key=root_settings.local_signing_key,
        logger=logger,
    ):
        yield
```

Inject `accounts: AccountsDep` from `src.accounts_runtime` for other-user lookups. A bot without an HTTP API
uses `accounts_client` with the same keyword arguments and no `app`, skipping verification key loading.

Import `UserDep`, `AdminDep` or `PublicDep` from `src.auth`. `AdminDep` requires `innohassle_admin`.
Use `PublicDep` only when a response depends on the viewer. Public resources and access-key URLs that ignore the viewer do not need `Accept`. Declare combinations in the service's `dependencies.py`:

```python
from typing import Annotated

from fastapi import Depends

from src.auth import Accept, Auth, ServiceJWT, UserJWT

User = UserJWT()
Bot = ServiceJWT("music-room/bot", act_sub="uid")
AiTools = ServiceJWT("music-room/ai-tools", act_sub="uid")
S2S = ServiceJWT("music-room/s2s", act_sub="all")
UserOrBotOrAiDep = Annotated[Auth, Depends(Accept(User, Bot, AiTools))]
S2SDep = Annotated[Auth, Depends(Accept(S2S))]
```

- The first matching alternative in `Accept` wins. `auth.matched` determines the active permissions, not other scopes on the key.
- Read the current user’s name, email and Telegram details from `auth.user`. Use Accounts lookups only for other people.
  Pass only needed fields or permissions to business logic.
- On routes accepting `ai-tools`, the signed actor sees the same data as an ordinary user, including other
  participants' details and the actor's linked calendar settings. AI does not inherit administrator or
  moderator roles. Resolve permissions in service dependencies, not response builders.
- Schedule never returns the Moodle token in a profile. For linked ICS exports, request an `access_key`
  for the exact `/users/{user_id}/linked/{linked_alias}.ics` path via `POST /users/me/get-schedule-access-key`.
- `auth.via_ai` and `auth.via_bot` reflect the matched alternative. Neither implies unrestricted service access.
- Share a route when callers need the same result: `Accept(User, Bot, S2S)`. The path is not a permission.
  Reserve `/s2s/` for distinct service behavior. `act_sub="all"` has no user.
- Schedule Assistant accepts owner-bound S2S for personal groups only. It compares the signed
  university email with the requested email because rosters store emails, not Accounts UIDs.
- Events uses the approved Clubs catalog for both host display and leadership.
- Music Room identifies the local profile by signed university email. A Telegram relink changes contact
  information, not profile ownership. The bot reads `/users/me` rather than submitting an alias.
- After changing `Accept`, review `x-accepts` in OpenAPI and update [the route table](tests/auth_routes.txt).
  Run `uv run -m pytest tests/test_auth_routes.py` and `uv run -m scripts.generate_clients`.

## Local development

Set `environment` once at the root of your untracked `settings.yaml`. Give each process its own `accounts.api_key`.
`uv run scripts/prepare.py` lists required scopes. A developer key (`inh_svc_dev_`) is bound to its owner without roles.

```yaml
environment: development
events_service:
  accounts:
    api_key: inh_svc_dev_... # Replace with your key.
  clubs_integration:
    api_url: http://127.0.0.1:8014
```

In every environment, Accounts and internal integrations default to `https://api.innohassle.ru/<aud>/v0`.
Each service sets its own `accounts.api_url` and `accounts.api_key`. Set `api_url` inside an integration to override its target.
Sport uses `https://sport.innopolis.university/api/v3`.
Enabled integrations require the caller’s API key at startup, unless a direct local target has a `local_token`.
The example uses local URLs and disables optional integrations. Set `enabled: true` to use one.
Omitting the block entirely leaves the integration enabled at its default URL.
Events requires Clubs for permissions and host details. The Music Room and Printers bots require their own APIs.
Music Room can run without bot reminders; Schedule Assistant can run without booking jobs or Outlook checks.

Use `async with service_http(accounts, settings.clubs_integration, audience="clubs") as http` in the lifespan.
Build the SDK directly, e.g. `ClubsClient(http, str(http.base_url))`. Keep actor headers on the request's SDK
instance, never on the shared HTTP client. Skip disabled integrations before opening a pool.

[ServiceToServiceAuth](src/auth/service_to_service.py) sends the process key only to a gateway. For local services
it uses the integration's `local_token` or obtains a one-day JWT cached privately in `~/.cache/innohassle/`.

When2Meet needs `room-booking/book-for-user` to book rooms. The gateway signs the meeting owner's UID from
`X-Innohassle-User-Id`. The backend `room-booking/s2s` scope alone cannot book for a user. For direct local calls,
use the owner's development JWT for the target audience. The client checks the signed identity and strips
actor headers. For bookings that require membership, use a session-issued token or a local test token with the
appropriate student/staff role, not a roleless developer key.

The SDK caches public keys until rotation and coalesces concurrent Accounts lookups. The checked-in
dev JWKS allows offline verification. Only `development` and `testing` allow local signing keys.
Both `staging` and `production` require gateway calls and the `innohassle-internal` issuer with `internal-jwks.json`.

For Swagger, call Accounts `POST /dev/internal-token?aud=clubs` with your session or developer key, then paste
the JWT into the local service's Authorize dialog. See [Local Accounts](https://github.com/one-zero-eight/accounts#local-accounts)
for local login. Once Accounts publishes its public development keys, sync them with `uv run -m scripts.sync_dev_jwks`.

### Offline/manual tokens

Run `uv run -m scripts.generate_local_signing_key` and put the PEM in root `local_signing_key: |`.
Generate a user token for Swagger or a service token for `clubs_integration.local_token`:

```bash
uv run -m scripts.generate_local_internal_token clubs --uid 507f1f77bcf86cd799439011 \
  --email local@innopolis.university --name Local --role student
uv run -m scripts.generate_local_internal_token clubs --scope clubs/s2s --act-sub all --sub local/client
```
