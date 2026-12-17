# Wardriving
A database for storing netstumbler captures. (Or captures from other wardriving programs down the road)

A 'Session' is an output file produced by running the scanner for a period of time.

I want the database to serve a few purposes.
- Store a list of mac addresses.
- Provide coordinates on when and where this mac address was 'seen' at
- What the name of the network was called at the time that it was seen.'

A few other considerations
- A mac address could technically be seen in multiple sessions. Or locations.
- No duplicates in the master mac address table.

## Plan and implementation status

This is a private localhost hobby application. Preserve distinct observations beneath
one MAC/SSID entry per session, with globally unique MAC records.

- [Implementation plan and milestones](docs/implementation-plan.md)
- [Confirmed decisions and open assumptions](docs/decisions.md)
- [NetStumbler formats and fixture baselines](docs/formats.md)
- [Imports, retries, recovery and storage operations](docs/operations.md)
- [Sighting map, GeoJSON contract, tiles and browser tests](docs/maps.md)

M0 establishes fixtures and input contracts. M1 adds a streaming NetStumbler
parser in `wardriving/parsers/` and a print-only inspection CLI. M2 adds the SQLite
schema, migration and database initialization CLI. M3 adds transactional scan
imports, exact-repeat accounting, retained originals, retry/recovery and CLI
inspection. M4 adds the FastAPI web app with browser uploads, paginated session /
network / observation lists, diagnostics and MAC history. M5 adds a bounded
GeoJSON map API and a Leaflet/OSM sighting map with marker clustering.
Import/maintenance locking currently requires POSIX (`fcntl.flock`; tested on Linux).

```shell
.venv/bin/python main.py sample_data/session1
.venv/bin/python main.py path/to/scan.txt --encoding cp1252
```

Use `--date YYYY-MM-DD` only when the export lacks a date; explicit source date
headers take precedence. The CLI preserves all valid source observations and
returns a nonzero exit status for parsing errors. This inspection command does
not persist or collapse observations; use the import command below to archive them.

## Run the localhost web app

After installing requirements and initializing the database (below):

```shell
.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

Open **http://127.0.0.1:8000/sessions** to upload and browse scans. No Node build
or JavaScript framework is required. No-GPS sessions have complete list/detail
views. Open **http://127.0.0.1:8000/map** or follow a located session's map link
to explore sightings over an OpenStreetMap basemap. Choose representative
session-network points or all retained observations; capped results are labeled
incomplete and can be narrowed by viewport, session, MAC/SSID and time filters.

Leaflet/MarkerCluster assets are pinned and served locally. By default, the map
loads external OSM tiles, disclosing your IP/viewed map area to that provider—not
SSID/MAC data. Visible attribution and provider terms apply. Set `WARD_TILE_URL=''`
to disable external tile requests; see [map configuration](docs/maps.md).

The server will not initialize or migrate a database automatically. It checks the
schema and recovers interrupted imports at startup without disturbing a live CLI
importer. Run one application process and keep it bound to loopback; no account
system or public/LAN deployment is provided.

For custom archive locations, use the same paths as the CLI:

```shell
WARD_DATABASE=/private/archive.sqlite3 WARD_STORAGE=/private/originals \\
  .venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

API clients first fetch `/api/csrf` with a cookie-preserving client, then send its
`csrf_token` as `X-CSRF-Token` on uploads. Browser forms do this through a hidden
field. The server rejects cross-origin writes and non-local host headers; no CORS
wildcard is enabled. See [web/API operations](docs/operations.md#localhost-web-app-and-api-m4)
for endpoints, limits and security details. `/openapi.json` provides API schemas
without loading external documentation assets.

## Database setup and schema

After installing development requirements below, initialize a fresh database:

```shell
.venv/bin/python -m wardriving.cli init-db ./wardriving.sqlite3
```

The parent directory must exist. Repeating the command upgrades a versioned
schema without deleting data. An unrelated, unversioned nonempty database is
refused; choose a fresh path instead. No captures are imported by initialization.

Import a capture and inspect its session:

```shell
.venv/bin/python -m wardriving.cli import sample_data/session1 --json
.venv/bin/python -m wardriving.cli import sample_data/session7-nogps.txt --json
.venv/bin/python -m wardriving.cli inspect-session 1 --json
```

By default originals are retained privately in `wardriving.sqlite3.sources/`.
Repeated file bytes return the existing successful session, even under a different
filename. No-GPS sessions are retained with NULL coordinates. Different sightings
of the same MAC/SSID are preserved; only exact records collapse with an occurrence
count. The source files in `sample_data/` are never changed.

Best-effort mode skips invalid essential rows with diagnostics; `--strict` rolls
back on a row error. Failed imports require `--retry-failed` to retry. Legacy
encoding and missing-date options are available on the import command too:

```shell
.venv/bin/python -m wardriving.cli import old-scan.txt --encoding cp1252 --retry-failed
```

Use `--db PATH` and `--storage PRIVATE_DIR` consistently for a custom archive.
Defaults are a 25 MiB source cap (`--max-bytes`) and 1,000 retained issue details
(`--max-issues`). See [operations](docs/operations.md) before increasing limits or
using `recover-imports` / `cleanup-storage`. One import runs at a time; competitors
get a bounded busy result. No background worker is required.

Five tables preserve distinct identities:

- `scan_session`: original file hash, import metadata/status, reported time bounds
  and summary counts.
- `mac_address`: globally unique canonical MAC; no mutable SSID or location.
- `session_network`: unique `(session_id, mac_id, ssid)`; SSID case and empty
  strings are preserved.
- `observation`: reported UTC time, nullable numeric coordinates, original radio
  data/raw fields and exact-record fingerprint/occurrence count.
- `import_issue`: diagnostic details capped by the import service; all issues
  are counted even when detail storage is capped.

See [db_diagram.md](db_diagram.md) and `wardriving/models.py`. Root `models.py`
only re-exports those classes; the incomplete legacy tables are no longer defined.

SQLite foreign keys, WAL (for file databases), and a 5-second busy timeout are
configured on each application connection. UTC datetimes must be timezone-aware
on writes and are restored as aware UTC on reads; SQLite stores naive UTC.
Coordinates are NULL as a pair or finite, valid signed degrees. Durations are
computed in seconds, not SQL clock times. Do not call `create_all()` to upgrade a
user database.

### Migration workflow

Alembic revisions in `migrations/versions/` are the schema authority. Initialize
or upgrade with the command above. For future schema changes, generate a revision
against a migrated development database, review it (including custom types and
constraints), and test it before applying. Back up data before upgrades; downgrades
can delete data and are not part of normal setup.

The equivalent standard Alembic command below uses the default URL in
`alembic.ini` (`./wardriving.sqlite3`, relative to the working directory):

```shell
.venv/bin/python -m alembic upgrade head
.venv/bin/python -m alembic current
```

`create_database.sql` is a **generated fresh-database snapshot**, including the
Alembic version row. It is not an incremental upgrade script. Regenerate from the
repository root after reviewed migration changes:

```shell
.venv/bin/python -m alembic upgrade head --sql > create_database.sql
```

Prefer the initialization CLI. If applying the snapshot manually, use a new,
empty SQLite database only, execute the whole file, and enable
`PRAGMA foreign_keys=ON` on every subsequent connection. Do not rerun it on an
existing database or use Alembic `stamp` to pretend unrelated tables are migrated.
Tests compare the snapshot's schema/version against a migration-created database.

## Development and tests

Tested with Python 3.12. From the project root:

```shell
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

Runtime dependencies live in `requirements.txt`; `requirements-dev.txt` includes
them and pytest. The pre-M0 baseline is 12 passing tests with pytest 8.3.5 and
SQLAlchemy 2.0.41. M2 replaces the placeholder database tests with real migrated
DB commit/reload, constraint, rollback, connection and migration tests. M3 adds
shared-service and CLI tests for real fixture imports, retries, crash recovery,
private storage, concurrency, and batched-query behavior.

Run only the new input-baseline tests:

```shell
.venv/bin/python -m pytest -q tests/test_fixture_baselines.py
```

The supplied text files in `sample_data/` are needed for the full suite, including
parser fixture tests. These files are currently untracked and contain real
scan identifiers; do not publish them automatically. The fabricated fixtures in
`tests/fixtures/netstumbler/` can be checked without private scan data:

```shell
.venv/bin/python -m pytest -q tests/test_fixture_baselines.py -k 'not supplied_sample'
```

Map/API tests run in the normal suite without external tile requests. Optional
real-browser smoke tests use a temporary localhost archive and intercepted tiles:

```shell
.venv/bin/python -m pip install -r requirements-browser.txt
.venv/bin/python -m playwright install chromium
WARD_RUN_BROWSER_TESTS=1 .venv/bin/python -m pytest -q tests/test_browser.py
```
