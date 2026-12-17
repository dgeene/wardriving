# Local archive operations (M5)

The parser, database schema, transactional CLI importer, localhost web/API and Leaflet sighting map are implemented. Supported imports are the two documented NetStumbler text variants; `.ns1`, WiGLE and Kismet imports remain unsupported.

## Platform and setup

Use Python 3.12 on a POSIX system (tested on Linux). The single-importer lock uses standard-library `fcntl.flock`; Windows support is not currently implemented. Keep the database and private storage on a local filesystem with reliable SQLite and advisory-lock semantics, not a network share.

From the repository root:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m wardriving.cli init-db ./wardriving.sqlite3
.venv/bin/python -m wardriving.cli import sample_data/session1
.venv/bin/python -m wardriving.cli import sample_data/session7-nogps.txt
```

`init-db` creates/upgrades the versioned database, does not import captures, and refuses unrelated unversioned nonempty databases. Keep its parent directory private. Newly created database files are chmod 0600 by this CLI; existing files are not chmodded automatically. Direct Alembic/snapshot creation does not set filesystem permissions for you.

The default import DB is `./wardriving.sqlite3`. Default source storage is `<database filename>.sources` beside it. Choose a consistent database/storage pairing and retain that configuration; source keys in the DB are relative to the selected storage directory.

```sh
.venv/bin/python -m wardriving.cli import /path/to/scan.txt \
  --db /private/archive.sqlite3 --storage /private/originals
```

Storage directories must have mode 0700 and must not be symlinks. The service creates missing storage directories privately; it refuses existing directories that grant group/other permissions. It never changes an existing directory's permissions for you. Uploaded filenames are display metadata only; both Unix and Windows path separators are removed from the basename and control characters are removed. Private originals use generated `sources/<sha256>` keys, with mode 0600. Original input files are read-only and remain untouched.

The default DB/sidecars, lock and source directory are ignored by Git. Custom paths are not automatically ignored: never stage private databases, originals, or real scan data by accident. Do not expose storage through static web hosting.

## Import options and inspection

```sh
# Explicit legacy encoding; no silent replacement/fallback decoding:
.venv/bin/python -m wardriving.cli import old-scan.txt --encoding cp1252

# Supply a date only for exports without one; source headers take precedence:
.venv/bin/python -m wardriving.cli import undated.txt --date 2012-06-29

# Strict mode rejects the import on its first row error (warnings alone are OK):
.venv/bin/python -m wardriving.cli import scan.txt --strict

# Useful for scripts and, later, the HTTP result contract:
.venv/bin/python -m wardriving.cli import scan.txt --json
.venv/bin/python -m wardriving.cli inspect-session 1 --json
```

`--format netstumbler_text` selects the current adapter but cannot bypass content validation. Extensionless text works; a filename/MIME type is not proof of format. Full `--help` is available on each subcommand.

Import result fields are `session_id`, `status`, `already_imported`, `counts`, bounded `issues`, `duration_seconds`, `gps_coverage`, and `error_summary`. A failed import's stable summary code remains available even with a zero-detail cap. Times are reported UTC; duration is the exported timestamp range, not proof of the true capture duration. Human output shows at most 20 retained issue details; JSON includes all retained details. CLI exit status is zero for ready/already-imported/ready-with-warnings results and one for failed imports/conflicts/configuration errors. A ready-with-warnings result may contain rejected rows; scripts should inspect the counters if they require zero errors.

### Counts and deduplication

One unique session-network per MAC/SSID/session is separate from the retained observations beneath it. Different timestamps, locations, signals, or raw source fields remain distinct. Only identical source fields plus the same resolved timestamp collapse, preserving an `occurrence_count` and the first source line. Fingerprint matches are checked against the serialized inputs before data is discarded.

For successful imports:

```text
source_row_count = accepted_row_count + rejected_row_count
accepted_row_count = observation_count + duplicate_row_count
accepted_row_count = sum(observation.occurrence_count)
```

An invalid GPS fix or optional radio field is generally a warning on an accepted row; it is not a rejected network. Failed imports retain attempted accepted/rejected row counts and diagnostics, but no new observations/networks/MACs. Successful-import aggregate identities therefore do not describe failed attempts. Strict/fatal errors stop parsing immediately; failure counters do not claim to inventory the rest of the file.

Summary counts and ready status are published in the same transaction as observation data. List/map scan-content queries restrict themselves to `ready` and `ready_with_warnings`. Recovery/cleanup is not a substitute for this filter.

### Limits

- Default source size cap: 25 MiB, enforced while streaming regardless of the claimed size.
- CLI override: `--max-bytes N` for intentionally larger local imports.
- Default retained diagnostic details: 1,000 per attempt, configurable with `--max-issues N` (zero retains counts only).
- All warnings/errors are counted; `omitted_issue_count` states how many details were not retained.
- Parser defaults: 65,536 bytes per physical line and 1,000,000 candidate records per file. The Python service accepts explicit `ParseOptions` limits; the CLI currently exposes only source byte/detail limits.
- Database work is batched at 200 source records per batch by default, but batches do **not** commit independently. The whole scan is one import transaction; memory use is bounded by a batch plus capped diagnostics, not by the entire scan.

Cumulative dataset capacity is separate from individual upload size. A million cumulative observations does not require a million-record file or a worker queue.

## Idempotency, failures and retry

SHA-256 of original file bytes identifies a session. Reimporting the same bytes returns the existing successful session, even with a different filename, encoding argument, or strictness option. `--retry-failed` does not reprocess a successful session. Successful-session reprocessing is not yet implemented.

Unsupported/oversized/unreadable inputs are rejected before a session is reserved, and staged files are removed. Supported but invalid text can create a `failed` session, keeping the private original and capped diagnostics. Fatal parser errors and persistence/collision failures roll back all newly inserted observations/networks/MACs. Existing history remains intact. Unexpected persistence errors are reported without raw SQL, source payloads, or stack traces in the result.

Retry a failed session explicitly, with corrected options if needed:

```sh
.venv/bin/python -m wardriving.cli import old-scan.txt \
  --encoding cp1252 --retry-failed --json
```

The same session ID is reused. Old diagnostics/counts are replaced for that attempt, and the new options are recorded. This is not a full attempt-history archive. A file that remains invalid fails again without leaking partial data. A retained original whose bytes no longer match its key is not overwritten silently.

## Single importer and interruption recovery

A nonblocking OS lock at `<database path>.import.lock` serializes import, recovery, and cleanup across service instances/processes. A competitor receives the stable `busy` error immediately; it does not wait indefinitely or mark the live session failed. The lock is held during staging as well as parsing/persistence. It is released when the process exits, including a crash. **Do not remove or replace the lock file while an application process could be using it.** Its continued existence does not mean the lock is held.

Every import first checks for interrupted sessions while holding the lock. Since a live importer cannot hold the same lock, remaining `processing` sessions are stale and become `failed` with `interrupted_import`. They are not automatically replayed. Recovery can also be invoked explicitly:

```sh
.venv/bin/python -m wardriving.cli recover-imports
```

Future web startup should invoke the same `recover_interrupted()` method before accepting imports, using the same DB path and service/lock convention. Ordinary readers do not need this lock. SQLite's finite busy timeout still applies if an unrelated writer holds a DB transaction. For imports using another process, always use this service rather than raw table writes.

## Filesystem crash windows and cleanup

SQLite and the filesystem do not share one transaction:

1. A crash while staging can leave a `tmp/upload-*` file, with no session.
2. A crash after retaining the original but before reservation can leave an unreferenced `sources/<sha256>` file.
3. A crash after reservation leaves `processing`; SQLite rolls back the observation transaction. Recovery marks the session failed and keeps the original for explicit retry.
4. A client/process failure after the final commit may still leave a completed session. Repeating the import returns its existing ID rather than duplicating it.

Clean generated orphans explicitly:

```sh
.venv/bin/python -m wardriving.cli cleanup-storage
```

This command holds the importer lock, performs recovery, and removes only generated temporary files and hash-named originals not referenced by any session. Failed sessions still reference their originals and are retained. Unknown filenames and symlinks are left alone. Use the **same configured storage directory** as normal imports; do not point this maintenance command at unrelated data. This is destructive cleanup of generated orphan files, not a command to purge failed sessions or scan sources supplied by the user.

## Backups and privacy

Captures reveal identifiers and location history. Keep the DB, source storage, and configuration private. Until an online backup workflow is implemented and tested in M6, stop all readers/importers, close SQLite connections, then back up the DB plus private original-source directory and DB/storage configuration together. Do not copy only the main `.db` file while WAL is active. SQLite's backup API is the alternative for an online database backup, but coordinating source retention still requires care.

No scan data is automatically uploaded or published. CLI JSON is untrusted source-derived text; escape it appropriately if displayed in HTML. The human report uses quoted diagnostic messages to avoid terminal control-sequence injection.

## Localhost web app and API (M4)

Install the updated requirements, initialize the DB explicitly, then run from the repository root:

```sh
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m wardriving.cli init-db ./wardriving.sqlite3
.venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

Access logging is disabled in the command above so SSID/MAC search query strings are not routinely written to request logs. Do not enable raw request/body logging for private captures.

Open `http://127.0.0.1:8000/sessions`. The UI uses server-rendered Jinja2 pages and local CSS, without a Node build, SPA or CDN scripts. External map tiles are loaded only on the map page when enabled. Upload one text capture; follow links to session diagnostics, session-network observations, and global MAC history. Empty SSIDs are labeled without altering the stored string. No-GPS sessions show an explicit no-location message and remain fully browsable. Mixed GPS sessions retain both subsets. Located session/MAC pages link to the M5 map; see [maps.md](maps.md) for its viewport and tile contracts.

`main.py` is now a thin ASGI entry point, with a compatibility wrapper for the original `python main.py FILE` print-only inspection command. The implementation of that inspection command lives in `wardriving/inspect.py`; unused legacy `Record`/`Session` parsing classes were removed after their public-parser replacements were tested. Importing `main` or constructing `create_app(Settings(...))` does not open/create/migrate a DB or initialize source storage. Engine/storage work occurs during ASGI lifespan startup and connections are disposed at shutdown.

Startup requires an existing DB at the current migration head. It does not silently migrate or create one. Interrupted imports are recovered with the same service lock used by CLI imports. If a live CLI importer holds the lock, startup permits readers and defers recovery; another browser upload gets `409 busy`, never marks the live import failed. Synchronous ingestion runs in a worker thread, not the async event loop. Read requests own one SQLite read snapshot so page totals and items agree while an import commits.

### Configuration

| Environment variable | Default | Meaning |
|---|---|---|
| `WARD_DATABASE` | `./wardriving.sqlite3` | Existing migrated file DB |
| `WARD_STORAGE` | `<DB filename>.sources` beside DB | Same private original-source root used by CLI |
| `WARD_MAX_UPLOAD_BYTES` | `26214400` (25 MiB) | Source-file byte limit |
| `WARD_MAX_ISSUES` | `1000` | Retained diagnostic detail cap for browser imports |

Paths are resolved once when settings are created. Database and source storage are rejected inside the packaged static directory. Host validation permits only `localhost`, `127.0.0.1`, and `[::1]`, with valid optional ports. Do not bind to `0.0.0.0`, expose the service on a LAN, or put it behind an unreviewed proxy: host validation is not authentication, and API clients are trusted local users. Public/LAN access still requires a separate security/deployment design.

### Endpoints and pagination

| Endpoint | Purpose |
|---|---|
| `GET /health` | Minimal liveness only |
| `GET /api/csrf` | Token JSON plus HttpOnly, SameSite=Strict cookie |
| `GET /api/formats` | Supported text adapter and explicitly unsupported planned formats |
| `POST /api/imports` | Single multipart upload; shared M3 service |
| `GET /api/sessions` | Session summaries; default completed-only |
| `GET /api/sessions/{id}` | Metadata/counts, UTC time bounds and valid GPS bounds |
| `GET /api/sessions/{id}/issues` | Paginated retained issues plus omitted count |
| `GET /api/sessions/{id}/networks` | Paginated network summaries and SSID/MAC search |
| `GET /api/networks/{id}/observations` | Paginated retained observations, including missing GPS |
| `GET /api/macs/{id}` | Address plus paginated cross-session MAC/SSID history |
| `GET /openapi.json` | Typed API contracts; interactive CDN-backed docs are disabled |

Read list parameters are `page` (default 1) and `limit` (default 50, maximum 200). Session lists additionally accept `q` (literal filename/name substring), `status` (`completed`, `all`, `processing`, `ready`, `ready_with_warnings`, `failed`), and aware ISO-8601 `start` / `end` timestamps. Time filters mean `start <= reported session start < end`; this is not an overlap query. A supplied range must have `start < end`. Blank browser filter fields mean absent filters. Session-network lists accept `q` as a literal SSID or MAC substring. Search is SQLite's case-insensitive ASCII-style matching; identity still preserves exact SSID case/content. `%`, `_` and SQL punctuation are not wildcard/SQL injection syntax in these filters.

Session ordering is newest import time then descending session ID; network/history ordering is ascending session-network ID; observations are reported time ascending (unknown last), ties by observation ID; issues are ascending issue ID. Pagination URLs preserve filters. Empty pages still include the matching total. Observation counts are retained records, not occurrence totals. Channel summaries return at most 32 distinct sorted channels, with `channels_truncated` if more exist. This cap prevents unbounded radio-summary lists.

Only ready/ready-with-warnings sessions expose networks/observations/history; failed/processing metadata and diagnostics remain available for management. The HTML session list defaults to all statuses so failures are discoverable, unlike the completed-only API default. Detail bounds are `{west,south,east,north}` or NULL when there are no valid located observations. They are numeric source-coordinate extrema, not AP estimates or an antimeridian-optimized map fit. The map endpoint uses its separate viewport/wrap contract described in [maps.md](maps.md). Private storage paths and DB paths are never included in API DTOs.

### Upload contract, limits and request protection

The upload is `multipart/form-data`, with exactly one `file` and optional `encoding`, `date_override` (`YYYY-MM-DD`), `strict`, `retry_failed`, and `format_id=netstumbler_text`. Browser checkboxes send `true`. Unknown/repeated fields and multiple files are rejected. Byte/detail caps are server settings, not client-controlled upload options.

A cookie-preserving nonbrowser client can use the API as follows (HTTPX is a development dependency):

```python
import httpx

with httpx.Client(base_url='http://127.0.0.1:8000') as client:
    token = client.get('/api/csrf').json()['csrf_token']
    with open('sample_data/session1', 'rb') as source:
        response = client.post('/api/imports',
            files={'file': ('session1', source, 'text/plain')},
            headers={'X-CSRF-Token': token})
    print(response.status_code, response.json())
```

HTML `/imports` uses the same upload helper and service, with a hidden token tied to the cookie. Successful forms redirect with `303` to the session; exact re-uploads display an already-imported notice. Failed-content forms render a `422` result linking to diagnostics. Unsupported files and retry conflicts display actionable error pages with appropriate status codes.

HTTP import results: `201` for a newly ready/ready-with-warnings result, `200` for already imported, `422` with the typed import result for failed supported content, `409` for busy/explicit-retry-required, `413` for oversized data, `415` for unknown format/non-multipart uploads. Malformed multipart framing or excess file/field parts is `400`; invalid options/filters are `422`; missing resources are `404`. Storage/internal errors are generic `500`, and unavailable DB operations are generic `503`. Failed imports never appear as successful empty sessions. Validation/SQL/internal responses do not disclose raw input, SQL or filesystem paths.

The ASGI middleware enforces an actual streamed whole-request cap of source limit + 64 KiB multipart overhead, including requests with absent/false Content-Length. The service independently enforces the source byte cap. Multipart parsing allows one file, six option/token fields, and at most 8 KiB per non-file field. Framework upload spools use temporary files as needed and are closed even on parser/read errors; private originals are still staged/hashed by the shared import service. The bounded synchronous import may outlive a disconnected client; retrying is file-hash-idempotent.

Unsafe requests with a different/null Origin or cross-site Fetch Metadata are rejected before body parsing. A valid double-submit CSRF token (cookie plus header or form field) is required even when Origin is absent. This is CSRF protection, not a login/token-based authorization system. Cookies are HttpOnly/SameSite=Strict (Secure under HTTPS). No wildcard CORS is enabled. Templates autoescape SSIDs, filenames, diagnostics and source metadata; no source-derived text is marked safe or inserted into HTML by JavaScript. Security headers include no-store, nosniff and CSP protections against framing and off-origin scripts/forms. M5 permits only the configured tile image origin on `/map`, with strict-origin-when-cross-origin Referer behavior for tile-policy compliance; other pages retain same-origin referrer behavior. Script/form protections are not weakened.

M4 tests exercise rendered HTML, HTTP contracts and service concurrency without requiring a browser installation. M5 adds optional real-browser smoke tests with intercepted tiles; million-record benchmarks remain M6 work. The tested Starlette HTTPX TestClient currently emits an upstream deprecation warning recommending HTTPX2; tests still pass, and no warning is suppressed.

## Sighting map (M5)

Open `/map` or a located session's map link. The browser queries `/api/map` for a
bounded viewport, clusters returned points, and shows source-safe popups. Default
representatives are real earliest sightings **after** all viewport/time/identity
filters; observation mode preserves every distinct retained located record. No-GPS
sessions remain in lists, never borrow locations, and receive a clear empty state.
Truncation is explicit; zoom/filter rather than assuming a capped map is complete.

The default basemap is the public OSM standard service. Set `WARD_TILE_URL` to a
compatible HTTPS `{z}/{x}/{y}` raster URL, along with `WARD_TILE_ATTRIBUTION` and
`WARD_TILE_ATTRIBUTION_URL` as required by that provider. Set `WARD_TILE_URL=''`
to disable external tiles. `WARD_MAX_MAP_FEATURES` may lower the 5,000-feature
hard cap. These are server settings, not scanner uploads. Coordinates, timestamps,
raw identifiers and DB schema are unchanged by M5.

Read [maps.md](maps.md) for complete query semantics, antimeridian/projection
handling, privacy/attribution requirements, provider-policy link, vendored asset
notices and optional Chromium setup. Map/API tests need no external service.
Browser tests are explicitly opt-in and intercept all external traffic:

```sh
.venv/bin/python -m pip install -r requirements-browser.txt
.venv/bin/python -m playwright install chromium
WARD_RUN_BROWSER_TESTS=1 .venv/bin/python -m pytest -q tests/test_browser.py
```

## Validation

```sh
.venv/bin/python -m pytest -q tests/test_imports.py
.venv/bin/python -m pytest -q tests/test_api.py
.venv/bin/python -m pytest -q tests/test_map.py
.venv/bin/python -m pytest -q
```

Tests use temporary migrated databases and private directories. Coverage includes fixture counts, exact duplicates across batches, global MAC history, best-effort/strict behavior, warnings/issue caps, encoding/date retries, collision checks, rollback after a write, competing import/recovery/cleanup operations, cross-process locking, real process interruption/SQLite rollback, cleanup, CLI JSON and bounded query/commit counts. Large workload benchmarking remains M6 work; no performance claim for a million observations is made by these small tests.
