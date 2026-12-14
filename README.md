# AnotherMe Calendar

An independent, single-user calendar application for
[AnotherMe](https://github.com/MatousVavra/AnotherMe). It owns its domain data in
`/data/calendar.db` (SQLite, WAL) and talks to Core only through the AnotherMe App SDK
contract: health probes, token-gated `/internal` endpoints, `/mcp` tools and the
OpenAI-compatible model gateway.

Events carry title, description, location, start/end (UTC instants) with an IANA
timezone, all-day flags, status, reminders, importance, hard deadlines, timing
constraints, scheduling windows, iCalendar RRULEs with exception overrides and
provenance links. Unknown imported properties are kept in `extra_json`. Recurrence is
expanded on read inside a bounded window. Reminders become Core notifications through
the app's `notifications` permission. Google Calendar is an optional projection with
reviewable conflicts, never the internal schema.

## Layout

```
calendar_app/   the FastAPI service, MCP tools and repository
migrations/     its own SQLite migrations
static/         the web shell served behind Core's proxy
tests/          pytest, against real temporary SQLite and ASGI transport
plugin.json     the AnotherMe manifest (id, permissions, settings, resources)
sdk/            a pinned copy of the AnotherMe App SDK (see below)
Dockerfile      the production image
```

## Development

The SDK is a pinned copy of `apps/sdk` from the AnotherMe repository until the SDK is
released as a wheel; refresh it by copying a newer version and re-running the tests.

```sh
python -m venv .venv
.venv/bin/pip install --require-hashes -r requirements.txt
PYTHONPATH=sdk .venv/bin/python -m pytest -q
```

Build the image from this repository root:

```sh
docker build -t anotherme-app-calendar .
```

## Releases

1. Bump `version` in `plugin.json` and tag `vX.Y.Z` (the tag must match).
2. The `release` workflow builds `linux/amd64` and `linux/arm64` and pushes
   `ghcr.io/matousvavra/anotherme-app-calendar` to GHCR using the repository's
   `GITHUB_TOKEN`.
3. Copy the digest from the run summary and generate the index entry:

   ```sh
   scripts/index-entry.py sha256:<64 hex>
   ```

4. Add or update that entry in
   [anotherme-plugins](https://github.com/MatousVavra/anotherme-plugins) via a pull
   request. Only entries listed there are installable from the store.
