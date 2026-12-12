# Authentication

This is the shared authentication guide for Monorepo and [Accounts](https://github.com/one-zero-eight/accounts).
It covers the gateway, SDK, credentials, local development and operator rollout.
**Gateway code, Angie configuration, gateway Compose and gateway tests live in Accounts**, not Monorepo.
Commands below state which repository root to use; never commit private keys, API keys or local settings.

## Architecture and credentials

```text
Browser / service → Angie → Accounts credential exchange → audience-bound JWT → receiving service
```

Angie is the entry point on both public/mirror and Docker-internal listeners. Accounts verifies the external
credential and issues a five-minute Ed25519 JWT for exactly one audience. Receivers verify signature, `kid`,
audience, environment-specific issuer and expiry locally, using signed actor/profile/role claims.

| Credential | Purpose and lifetime |
| --- | --- |
| Signed session cookie | Browser identity; sliding fourteen-day lifetime, not revocable server-side |
| `inh_svc_` API key | One per production process; `auto` (14 August rotation) or `in-3-month` expiry |
| `inh_svc_dev_` API key | Access to your own data; chosen expiry up to 30 days; no roles in its JWT |
| `inh_tv_` API key | Room TV credential from the device flow; ten-year expiry, Room Booking only |
| Internal JWT | Angie → one receiver; five minutes, never accepted as an external gateway credential |
| Development internal JWT | One-day credential for local services, not accepted in production |
| Mirror transfer code | Hashed, atomic, single-use code; expires after one minute |

API keys contain 43 random base62 characters followed by six base62 CRC32 characters. The checksum rejects
scanner noise; authentication uses SHA-256 hashes stored in MongoDB. Keys are shown once. Leak-scanner pattern:
`inh_(svc_dev|svc|tv)_[0-9A-Za-z]{49}`. Stored scopes can change without reissuing a key; revocation/scope changes
may take 30 seconds to reach the gateway cache. Already issued internal JWTs remain valid until expiry.

### Identity, roles and scopes

- **User:** identity is `uid` (with matching `sub`), plus email, name, Telegram identity and roles
  (`innohassle_admin`, `staff`, `student`). User-only endpoints reject service credentials.
- **S2S:** service `sub` is an audit label, not a user ID or permission. `scope` contains only grants for the
  requested audience. `act_sub=all` means no user; S2S profiles work only under `/s2s/`, with explicit targets.
- **On-behalf:** explicitly enabled `bot` / `ai-tools` operations use the signed `act_sub` user and their rights.
  The client selects an actor at the gateway with `X-Innohassle-User-Id`, or `X-Telegram-User-Id` for bot profiles.
  Sending both headers, duplicates or invalid values is forbidden. Receivers never trust these headers for
  internal JWTs; local/development internal credentials must omit them.
- **Developer key:** any registered scopes may be requested, including S2S, but `act_sub` is always the owner.
  Roles are omitted even for an administrator's key. It cannot impersonate another owner or obtain unrestricted
  S2S access. Only operations declaring `act_sub="uid"` accept it and must enforce ownership/filter results.

Profiles are independent: `bot` does not grant `s2s` or `ai-tools`. The closed registry in
[Accounts `ApiScope`](https://github.com/one-zero-eight/accounts/blob/main/src/modules/api_keys/schemas.py)
also contains action grants: `accounts/read-users`, `accounts/export-users`, `accounts/issue-sport-token` and
`schedule/import-schedule`. Unknown or suffixed scopes are rejected; there are no new `:me` scope variants.
Accounts reads/export/sport issuance enforce the same owner binding. Explicit bearer credentials cannot inherit
privileges from an administrator cookie.

## Issuing and revoking API keys

Use Accounts Swagger with your signed-in session:

- Administrator: `POST /api-keys`, `GET /api-keys`, `POST /api-keys/{id}/revoke`.
- Any user, for their own developer keys: `POST /api-keys/me`, `GET /api-keys/me`,
  `POST /api-keys/me/{id}/revoke`. The owner comes only from the session, not request data.
- Room TV: approve the existing device flow to issue its opaque key; approval requires an administrator.

Issue one least-privilege production key per process, not a shared Monorepo credential. From the **Monorepo root**,
`uv run scripts/prepare.py` prints the required outgoing scopes per configured process without issuing keys.
Self-profile/admin decisions use signed claims; retain `accounts/read-users` only for actual other-user lookups.

## Settings and service integration

Root `environment` is mandatory in both repositories. Monorepo accepts `development`, `testing` or `production`;
there is no root `accounts` credential or mock-user JSON mode. Configure each process separately.
`clubs_service` configures Clubs itself. `events_service.clubs_integration` tells Events how to reach Clubs.
The caller’s API key belongs in `events_service.accounts`, not in the integration.

For an existing `settings.yaml`, append `_integration` to the service connections you configured
(e.g. `clubs` → `clubs_integration`, `room_booking` → `room_booking_integration` and `sport` → `sport_integration`).
Keep `accounts` and the top-level `*_service` names unchanged. For optional integrations, omit the field to disable
the connection or set it to `{}` to use the default URL.

```yaml
environment: development
events_service:
  accounts:
    api_key: inh_svc_dev_... # Your own key, in untracked settings only.
  clubs_integration:
    api_url: http://127.0.0.1:8014
```

In production, calls to Accounts and other services use the internal Angie listener by default, e.g.
`http://gateway:8080/accounts/v0` and `http://gateway:8080/clubs/v0`. Official public/mirror gateway URLs are also
supported. Services send their API keys to the gateway, not directly to the target service.

### SDK

[InNoHassleAccounts](src/inh_accounts_sdk.py) verifies the Ed25519 signature, key ID, issuer,
expiry and exact audience. Production uses the internal JWKS, development uses the development JWKS.
The SDK refreshes keys when it encounters a new key ID. It never accepts RS256.

### Adding service authentication

In Monorepo, use [accounts_runtime.py](src/accounts_runtime.py) around the whole application lifespan so failures
in other startup/shutdown resources also close the SDK:

```python
from contextlib import asynccontextmanager

from fastapi import FastAPI

from src.accounts_runtime import accounts_lifespan
from src.my_service.config import settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with accounts_lifespan(app, "my-service", settings):
        yield
```

Inject the application’s Accounts client as `accounts: AccountsDep` (from `src.accounts_runtime`).
FastAPI shares this instance between token verification and the handler. Pass it explicitly to helpers that need it.

Use `INH_TOKEN_AUTH` for users, `INH_ADMIN_AUTH` for the signed `innohassle_admin` role, or an explicit
[Accept](src/auth/accept.py) for delegation. For example:

```python
User = UserJWT()
Bot = ServiceJWT("music-room/bot", act_sub="uid")
UserOrBotDep = Annotated[Auth, Depends(Accept(User, Bot))]
```

Use `auth.user` for the signed user. Never read actor headers in services. Add `NoToken()` only
for public operations. A malformed credential is not an anonymous request. The OpenAPI extension
`x-accepts` lists the actual alternatives including nested dependencies. Use
`uv run -m scripts.generate_clients` after changing service access.

### Service-to-service authentication

Attach [ServiceToServiceAuth](src/auth/service_to_service.py) to the HTTP client once at startup.
For example, Events calls Clubs using its own Accounts credentials:

```python
async with accounts_lifespan(app, "events", settings) as accounts:
    auth = ServiceToServiceAuth(accounts, settings.clubs_integration, audience="clubs")
    async with httpx.AsyncClient(base_url=auth.api_url, auth=auth) as http:
        app.state.clubs = GeneratedClubsClient(http, auth.api_url)
        yield
```

## Local development

### Local services with official Accounts

Issue your own developer key with the required registered scopes and configure the process `accounts.api_key`.
For Swagger, call `POST /dev/internal-token?aud=<service>` in official Accounts Swagger with your session, or with
your developer key for a service credential. Paste the returned JWT into the local service's Authorize dialog.
The endpoint accepts only sessions and developer keys, not normal service/TV keys.

`ServiceToServiceAuth` selects credentials by the target service’s URL:

- For the public gateway, its mirror or the internal gateway, it sends the caller’s `accounts.api_key`.
- For a local service, it uses that service’s `local_token` if configured. Otherwise the SDK requests
  `POST /dev/internal-token?aud=<service>` and caches the one-day JWT in `~/.cache/innohassle/`.
  Cache files are private (0600) and separate for each Accounts URL, audience and API key.

A developer key works only on routes that explicitly allow access to the owner’s data.

Once published and synced, the official public dev JWKS permits offline verification; network access is needed to obtain a
new one-day token, refresh an unknown rotated kid or make real production API calls. If the official host is
unreachable, configure the mirror `https://p.inh.tatar/accounts/v0`. If official dev JWKS has not been published yet,
use a local signing key or local Accounts; do not fabricate an official trust asset.

### Offline/manual tokens

From the **Monorepo root**:

```bash
uv run -m scripts.generate_local_signing_key
```

Paste the private PEM into root `local_signing_key: |` in untracked local settings. Use your own key for the local
services under test; receivers retain only its public part. Production refuses this setting. Generate a user or
service credential with manually specified claims:

```bash
uv run -m scripts.generate_local_internal_token clubs --uid 507f1f77bcf86cd799439011 \
  --email local@innopolis.university --name Local --role student
uv run -m scripts.generate_local_internal_token clubs --scope clubs/s2s --act-sub all --sub local/client
```

User flags include `--uid`, `--email`, `--name`, `--telegram-id`, `--telegram-username`, repeated `--role`.
Service flags use repeated registered `--scope <aud>/...`, `--sub` and `--act-sub all|<uid>`; for on-behalf testing,
provide the actor UID/profile. Tokens use `kid=local`, `iss=innohassle-internal-local` and default to one day
(`--ttl` overrides seconds). Use a user token in Swagger, or set `local_token` for the target service,
e.g. `events_service.clubs_integration.local_token`. The audience must match the receiver. Local-key-only startup
makes no Accounts HTTP request; these credentials cannot authenticate to production.

### Local Accounts

Run commands from the **Accounts root**, following its general installation instructions. In development,
Ed25519 and legacy RSA keys are generated on first startup and persisted in MongoDB; OpenSSL setup is unnecessary.
The local session cookie is `inh-session`, without Secure, for HTTP localhost.

1. Issue your own production `inh_svc_dev_` key with `accounts/read-users`.
2. Configure `prod_accounts: {api_url: https://api.innohassle.ru/accounts/v0, api_key: ...}` in local Accounts settings.
3. Call `POST /innohassle-local-dev/login?user_id=<your UID>` to copy only your own profile into the local database.
   No arbitrary-user impersonation or copied production administrator privilege is offered.
4. Run `uv run -m scripts.make_admin <uid>` for local administration; it refuses production.

Point local receivers' `accounts.api_url` at this Accounts instance; they fetch its dev JWKS instead of official
committed keys. Exercise `GET /internal/token?aud=clubs` directly with the local cookie or a local service key;
the JWT comes back in `X-Internal-Authorization`. Local service keys require a local gateway for
service-to-service calls; they cannot use `/dev/internal-token`. Accounts Swagger uses the local session automatically.

## Gateway operation (Accounts repository)

Accounts owns `gateway/angie.conf`, shared `gateway/locations.conf`, `gateway/snippets/inh-auth.conf`,
`gateway/monorepo.compose.yaml`, standalone `docker-compose.gateway.yaml` and `tests/gateway/`.
Monorepo owns only the receiving services, SDK, callers and consumer-side gateway HTTP mocks.

From the **Accounts root**, with Docker Compose >= 5.3.0:

```bash
MONOREPO_DIR=../monorepo docker compose -f docker-compose.gateway.yaml --profile gateway config --quiet
MONOREPO_DIR=../monorepo docker compose -f docker-compose.gateway.yaml --profile gateway up --build
```

Do **not** merge this standalone file with Accounts' local-only `docker-compose.yaml`. `MONOREPO_DIR` selects the
sibling checkout (e.g. `../monorepo-s2s`); Compose include preserves its build contexts, settings mounts and database
resources while removing API host ports. Accounts builds from its own checkout; `ACCOUNTS_SETTINGS_PATH` optionally
selects its settings file. The combined stack uses the included Mongo host `mongodb`, not the original Accounts-only
Compose host `db`. Configure `mongo.uri` deliberately; the original Compose file/volume remains unchanged.

For an existing combined stack, retain its Compose project name with `-p` to preserve network/volume identities.
Do not start a second project or silently switch an existing database URI; this configuration does not migrate,
rename or delete existing data. The local public listener binds loopback :8088; :8080 stays Docker-internal.
Only the trusted TLS edge should reach the public listener and set `X-Forwarded-Proto`; Angie preserves http/https
and otherwise uses its own scheme. Adjust trusted deployment ingress rather than exposing the internal listener.

Both listeners use the same routes. Authentication cache TTL is 30 seconds; its key isolates audience, original
method, Origin, full Cookie, Authorization and both actor-selection headers. Angie forwards method/body/query and
Upgrade, strips external cookies/actor/internal headers for receivers, and preserves Accounts authentication.
`/accounts/v0/internal/` is closed on both listeners. Unsafe cookie-authenticated requests require an allowed Origin;
CORS remains in receivers, anonymous preflight is allowed, and WebSockets authenticate once at handshake.

## Release order

1. Deploy Accounts with Ed25519 keys, the token exchange (including old JWTs), sessions and API keys.
   Once the public development keys are available, run `uv run -m scripts.sync_dev_jwks` and review the public file.
2. Issue each service and bot its own API key. Configure its outgoing scopes and set the root environment.
3. Release Angie and the new services together. Only the gateway should be reachable externally.
4. Move the website to cookies and reissue Room TV keys. Monitor old credential use in Accounts.
   Remove the old exchange in Accounts after clients have migrated. Services need no further change.

## Authentication tests

Use shared test infrastructure and isolated settings, not production credentials or services. Tests generate signing
keys in memory; Accounts database tests persist development keys only inside their isolated worker/run database,
reset documents between tests and drop that database once at the end. Reuse the shared Mongo replica set with the
65,536-file soft limit; pytest never starts infrastructure. See [TESTING.md](TESTING.md) for Monorepo infrastructure.

From the **Accounts root**, point `SETTINGS_PATH` at isolated test settings:

```bash
ACCOUNTS_TEST_MONGO_URI='mongodb://test:test@127.0.0.1:37017/?authSource=admin&directConnection=true&replicaSet=rs0' \
  uv run -m pytest
```

The real Angie boundary stack is opt-in. Start it explicitly from the **Accounts root** before pytest:

```bash
docker compose -p gateway-stage1-tests -f tests/gateway/compose.yaml up -d --wait
GATEWAY_TESTS=1 uv run -m pytest tests/gateway/test_gateway.py -q
```

It binds only loopback 18980/18981/18982, simulates Accounts/upstreams and checks both real listeners; the normal
Accounts suite skips it without `GATEWAY_TESTS=1`. Monorepo retains a separate-process Music/Printers/notification
chain with actual receiver signatures. Only external HTTP/equipment boundaries are simulated; no live Telegram,
Exchange invitations or physical printing/scanning are needed for auth verification.
