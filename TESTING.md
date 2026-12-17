## Testing

### Main principle

Write tests that verify user-visible behavior and service contracts, not incidental implementation details.

Prefer realistic integration tests when they are practical. Use mocks only at system boundaries: external APIs, third-party services, and nondeterministic or external network dependencies.

### Running tests

Run commands from the repository root. Use Docker Compose **5.3.1** (minimum **5.3.0**) and ensure the shared test infrastructure is running:

```bash
docker compose -f docker-compose.test.yaml up --wait
```

Note that the test infrastructure will be stopped after 1 hour of inactivity. If the developer already started it, reuse it rather than starting another stack.

Run all tests in one process:

```bash
uv run -m pytest
```

For focused changes, select one or more service suites:

```bash
uv run -m pytest tests/clubs/
uv run -m pytest tests/schedule/ tests/schedule_assistant/
```

CI runs the full suite in one job and one pytest process, with shared infrastructure and combined test/coverage reports. Native allocation profiling is separate from this correctness run: `--memray` can segfault with Python 3.14.4 and greenlet-backed async SQLAlchemy in TestClient threads (reproduced with Memray 1.19.3 and 1.21.0, including without coverage). Profile selected tests only after checking that the interpreter/profiler combination is compatible; do not add `--memray` to the required CI command.

To run the full suite locally with parallel workers:

```bash
uv run -m pytest -n auto --dist=loadscope
```

Shared MongoDB fields and settings belong in `BeanieDocumentMixin`, which is not a Beanie `Document`. Concrete models inherit from the mixin and `Document` directly so initializing one service cannot mutate a shared document base and corrupt models imported later.

Useful variants (replace `clubs` with the service under test):

```bash
uv run -m pytest tests/clubs/ --lf
uv run -m pytest tests/clubs/ -k "some expression"
uv run -m pytest tests/path/to/test_file.py
uv run -m pytest tests/path/to/test_file.py::test_name
uv run -m pytest tests/clubs/ -n auto --dist=loadscope
uv run -m pytest tests/clubs/ --cov=src/clubs --cov-report=term-missing
```

### Test design

Good tests should be:

* independent from test order
* explicit about expected behavior
* small enough to identify the broken feature
* realistic enough to catch integration bugs
* stable under parallel execution

Avoid tests that depend on hidden global state, production services, arbitrary sleeps, or exact ordering unless ordering is part of the API contract.

Do not write tests for migrations.

### Infrastructure

Use shared test infrastructure and existing fixtures. Tests and fixtures must not launch Docker or start databases, object stores, or service containers internally. The developer starts `docker-compose.test.yaml`; CI uses native GitHub Actions `services` for PostgreSQL, MongoDB, and MinIO, without Compose or lazytainer. GitHub manages CI service startup and cleanup.

The local stack uses lazytainer. Both environments expose MongoDB `37017`, MinIO API `19000`, MinIO console `19001`, and PostgreSQL `35432`. These differ from the development stack ports, so both local stacks can run together. Locally, reuse the shared stack across service suites; in CI, the full-suite job shares one set of service containers.

MongoDB runs as an authenticated single-node replica set `rs0` locally and in CI so Beanie migration transactions work. Locally, `scripts/mongodb/entrypoint.sh` generates an authentication key in the persistent `/data/configdb` volume. CI creates an ephemeral key in the service command because containers start before checkout. Both use `scripts/mongodb/ready.js` to bootstrap an uninitialized replica set once and report readiness only after it is a writable primary; CI copies the script into its MongoDB container after checkout and waits up to 180 seconds before pytest. Host connections use `directConnection=true&replicaSet=rs0`. Preserve existing local data/config volumes; never delete them to work around migration or readiness failures.

Tests should run against test settings only. Never hardcode production credentials, URLs, buckets, databases, or tokens.

When parallel test execution is enabled, assume multiple workers may run tests at the same time. Use isolated names, unique test data, or existing cleanup fixtures. Compare the resolved database targets before fixture setup: different services and concurrent runs must not share a database or migration history. Do not run two migration runners against the same database simultaneously.

### Database setup

`schedule` and `schedule_assistant` fixtures provision isolated PostgreSQL databases **before** applying the existing Alembic history to head, then start the API. Do not use `create_all()` as a substitute for upgrades or blindly `stamp head`. Keep published revisions and migration histories unchanged.

Do not write tests for migrations. Fixtures may apply migrations to prepare schema for behavior tests; do not assert upgrade paths, revision effects, or schema diffs against Alembic/Beanie history.

See [Database migrations](DATABASE.md#migrations) for startup, serialization, and rollback rules.

### Mocking

Mock external systems, not the code under test.

Acceptable mock targets include:

* external HTTP APIs
* authentication providers
* third-party services
* time-sensitive or nondeterministic boundaries

Avoid mocking internal repositories, services, or business logic when the behavior can be tested through the public API.

You could use `respx` for mocking external HTTP APIs, you can search for examples in the repository.

### Assertions

Assert outcomes, not implementation steps.

Prefer:

```python
assert response.status_code == 404
assert response.json()["detail"] == "Club not found"
```

Over:

```python
assert some_internal_function_was_called
```

For successful responses, assert the fields that define correctness. Avoid asserting entire payloads when only a few fields matter.

### Test data

Use clear, minimal test data.

When creating persistent records, files, buckets, objects, slugs, or IDs, make them unique unless the test specifically verifies conflicts.

Do not rely on data created by another test.

### External network

Tests must not call real external services. All external network interactions should be mocked, stubbed, or routed through controlled test infrastructure.

### Debugging

For visible output:

```bash
uv run -m pytest tests/clubs/ -s
```

For verbose output:

```bash
uv run -m pytest tests/clubs/ -vv
```

For one failing test:

```bash
uv run -m pytest tests/path/to/test_file.py::test_name -vv -s
```

### Coverage

Coverage is useful for finding untested areas, but it is not the goal by itself.

Prefer meaningful tests for important behavior over shallow tests written only to increase coverage numbers.


### Commit messages

Use `test(service, ...): description` or `test: description` format for commit messages when adding or updating only tests or test infrastructure.
