# Wardriving database implementation plan

Status: M0 through M5 implemented; M6 stabilization, backup/restore and workload benchmarking are next. Observation retention, private-localhost deployment, fresh-database setup and hobby-scale scope are confirmed by the user. Remaining defaults are identified below.

## 1. Goal and scope

Build a small, local-first Python web application that:

1. Imports existing NetStumbler text exports as scan sessions.
2. Stores a global, unique inventory of observed MAC addresses.
3. Preserves the SSID, time, location, and radio information reported in each session.
4. Displays located sightings over an OpenStreetMap basemap.
5. Provides searchable session/network lists, including sessions without GPS.
6. Supports additional import adapters without rewriting persistence or the UI.

Here, **app** means the backend/importer plus a browser UI, not a new mobile scanner. Confirm this assumption before implementation.

### MVP boundaries

Included: NetStumbler text, SQLite, CLI import, single-file browser upload, session list/details, network list/details, bounded map queries, import diagnostics, migrations, tests, backup instructions.

Deferred: `.ns1` decoding, other real importers, live scanning, mobile apps, multi-user accounts, public hosting, AP location estimation, heatmaps, route reconstruction, offline tiles, packet-capture analysis, background job infrastructure, bulk uploads, geocoding, vendor lookup, and rich security classification.

## 2. Findings from this repository

### Current code

- `main.py` parses tab-separated data and prints results; it does not persist imports.
- It expects the date on physical line four and assumes every later row is data.
- `Record.hashify()` hashes MAC + SSID, while equality compares MAC + SSID + time. These represent different notions of equality.
- The bounded deque automatically evicts entries. Its subsequent `len(...) > queue_depth` condition can never fire, so the hash set actually deduplicates across the entire file.
- Deduplicating MAC + SSID loses subsequent times, locations, channels, and signals.
- Empty/single-record files, malformed fields, encoding problems, midnight rollover, and comments between records are not safely handled.
- `models.py` has three incomplete tables, string coordinates, no foreign keys, and no MAC uniqueness constraint. A duration is declared as `Time`, which is not an elapsed-time type.
- `db_diagram.md` contains placeholder capture fields unrelated to scans.
- `create_database.sql` is empty.
- Existing database tests do not create tables, insert, commit, or reload records.
- Baseline: `.venv/bin/python -m pytest -q` passes **12 tests**. Passing these tests is not evidence of working ingestion/persistence.

### Measured sample fixtures

Counts below exclude the four header lines. Exact duplicate counts compare all 13 source fields, not only MAC/SSID/time.

| File | Export kind | Rows | MACs / MAC+SSID pairs | Distinct full rows | Exact duplicates | GPS rows |
|---|---|---:|---:|---:|---:|---:|
| `sample_data/session1` | `wi-scan summary with extensions` | 44 | 44 / 44 | 44 | 0 | 44 |
| `sample_data/session7-nogps.txt` | `wi-scan with extensions` | 1,362 | 197 / 197 | 1,313 | 49 | 0 |
| `sample_data/session7-nogps-subsample.txt` | `wi-scan with extensions` | 200 | 48 / 48 | 180 | 20 | 0 |

Additional observations:

- All text samples have CRLF line endings and 13 tab-separated fields.
- The GPS sample has no extension, so extension-only format detection is insufficient.
- All three headers report date `2012-06-29` and NetStumbler 0.4.0.
- GPS sample times: `17:10:41`–`17:12:00` GMT, a reported-time span of **79 seconds**.
- Full no-GPS sample times: `21:51:53`–`22:00:31` GMT, a span of **518 seconds**.
- Subsample times: `21:51:53`–`21:55:30` GMT, a span of **217 seconds**.
- No-GPS coordinates are `N 0.0000000`, `E 0.0000000`.
- SSIDs can be empty. There are four empty-SSID records in the GPS sample.
- SSIDs contain spaces, punctuation, and potentially meaningful trailing whitespace.
- The no-GPS file includes `BSS` and `ad-hoc` types.
- Its signal triple includes `[ 0 -32618 -32618 ]` in 326 rows. Do not display this as normal signal strength or assume the positive signal values are dBm.
- MAC/SSID/time alone produces only 1,249 distinct keys in the full no-GPS sample, versus 1,313 distinct full rows. Even that key discards different measurements at the same second.
- None of the text fixtures demonstrates a MAC changing SSID; synthetic tests must cover it.
- `file` identifies `sample_data/20120629134817-session1.ns1` as a NetStumbler log with 469 stations. This is identification only, not validation of a decoder. Do not assume the 44-row text file is its complete equivalent.

## 3. Confirmed decisions and remaining defaults

Confirmed by the user:

- Preserve distinct observations beneath the unique session MAC/SSID entries.
- This is a private localhost application, not a public or multi-user service.
- This is a hobby project: thousands of records, potentially around one million, not country-wide coverage.
- Start with a fresh database; no legacy data/schema conversion is required.

See `docs/decisions.md` for the decision record. For sizing, interpret one million as approximate cumulative retained observations across sessions, not a required single-upload size; individual file sizes remain unknown. Keep the architecture simple and test this upper range before adding infrastructure. The table below marks confirmed choices; other entries remain recommended defaults, including sighting-marker semantics.

| # | Question | Recommended default | Consequence of a different answer |
|---|---|---|---|
| 1 | Preserve changing observations, or permanently retain only one row per MAC/SSID/session? | **Confirmed:** preserve distinct observations; show one summary entry per MAC/SSID/session. | Summary-only storage loses location/time/signal history and changes map behavior. |
| 2 | Are map markers sightings or estimated physical AP locations? | Scanner-reported sighting coordinates; never claim these are AP locations. | AP estimation requires a separate algorithm and model. |
| 3 | Local private app, trusted LAN, or public/multi-user service? | **Confirmed:** private localhost app. Plan for one user and localhost binding. | LAN/public use needs authentication, TLS, authorization and possibly ownership in the schema before deployment. |
| 4 | Rough expected file size, observation count, and simultaneous users? | **Confirmed scope:** hobby project, thousands to roughly one million records. Recommended: SQLite, one importer at a time, configurable 25 MiB browser upload cap; individual file sizes are still unknown. | Benchmark cumulative volume separately from upload size. Optimize SQLite queries/indexes first; do not add workers or PostgreSQL just because the database reaches one million rows. |
| 5 | What should uploading the same file twice do? | Return the existing session; never create a duplicate successful session. | Intentional duplicate sessions need an explicit override/import-source model. |
| 6 | Keep original uploaded files? | Yes, privately, to support debugging and reprocessing. | No retention reduces storage/privacy exposure but limits auditability and recovery. |
| 7 | Which next export formats matter most? | Scaffold WiGLE WiFi CSV, Kismet `.kismet`, and legacy Kismet CSV/NetXML; implement only after obtaining versioned fixtures. | Priorities change adapter work, not the core architecture. |
| 8 | Should `.ns1` be an early requirement? | Optional milestone after text ingestion/UI work. | If required early, run a separate format/library feasibility investigation first. |
| 9 | Best-effort imports or reject the whole file on any bad row? | Skip invalid essential rows with diagnostics; retain valid rows; fail if none survive. Offer CLI strict mode. | Strict-only behavior is simpler but makes historical files harder to use. |
| 10 | Need global history for a MAC and SSID changes? | Yes, read-only MAC history across sessions. Never attach a mutable global SSID to a MAC. | Removing this simplifies the UI, not the underlying identity model. |

## 4. Recommended technology

- **FastAPI + Uvicorn**: small Python application with typed API validation and useful API documentation.
- **Jinja2 + ordinary HTML/CSS + small JavaScript modules**: server-rendered pages, native upload form/fetch, no SPA or Node build pipeline required.
- **Leaflet** with a configurable OSM-compatible raster tile provider; marker clustering for overlapping sightings. Vendor/pin frontend assets rather than relying on unversioned CDN scripts.
- **SQLAlchemy 2.x**, synchronous sessions: builds on the existing dependency. No need for async database code.
- **SQLite** for the planned hobby-scale application: foreign keys enabled on every connection, WAL and a bounded busy timeout for the local-file database. Roughly one million observations is a reasonable benchmark target, not an automatic migration threshold. Use indexed/paginated queries and bounded map responses; measure expensive counts and spatial queries.
- **Alembic**: authoritative schema migrations. Do not maintain independently edited SQL and ORM definitions.
- **pytest + HTTP test client**; add a small browser smoke suite when the map is implemented.
- Standard-library `argparse` for the CLI. Add dependencies only when a milestone actually uses them.

Flask is a reasonable alternative if HTML-only development is preferred. FastAPI is recommended because the map and importer already benefit from a small typed JSON API. Django's admin/auth/ORM ecosystem is not needed for the proposed MVP. Avoid Redis, Celery, PostGIS, and React until there is a demonstrated requirement.

## 5. Data model and invariants

### 5.1 Three distinct kinds of identity

1. **MAC identity:** a canonical observed BSSID/MAC, unique globally. This is an observed address, not proof of a permanent physical device; spoofing/randomization can exist.
2. **Session-network identity:** `(session_id, mac_id, ssid)`; one list entry for each MAC/SSID combination in a session.
3. **Observation identity:** a distinct source record beneath that session-network. Later times or different measurements remain separate observations.

A MAC seen in two sessions references the same MAC row but different session-network rows. A MAC reporting two SSIDs in one session produces two session-network rows. Different MACs broadcasting the same SSID never merge.

**Use database composite uniqueness, not MD5(MAC + SSID), for network identity.** This expresses the actual rule without ambiguous concatenation or hash-only collision handling. Empty SSID is `''`, not SQL NULL, so uniqueness works consistently. Preserve SSID case and meaningful content; do not case-fold or Unicode-normalize it for identity. Search behavior is separate from identity behavior.

Hashes still have useful, separate roles:

- SHA-256 of original file bytes for idempotent uploads.
- Versioned SHA-256 record fingerprint for exact source-record deduplication within a session-network.

### 5.2 Proposed tables

Names below are the new target schema, not a claim about existing tables.

#### `scan_session`

| Field | Type / rule | Purpose |
|---|---|---|
| `id` | integer PK | Local session identity |
| `display_name` | text | User-visible label, default sanitized filename |
| `original_filename` | text | Display metadata only; never used as a storage path |
| `source_sha256` | 64-character text, unique, not null | File-level idempotency |
| `source_size_bytes` | nonnegative integer | Import audit |
| `source_storage_key` | text, nullable | Server-generated private file identifier |
| `format_id` | text | Stable adapter ID, e.g. `netstumbler_text` |
| `format_variant` | text | Summary/detail/version information |
| `source_creator` | text, nullable | Scanner application/version from header, not uploader identity |
| `parser_version` | text | Reproducibility; include fingerprint version in parser metadata |
| `import_options` | JSON | Encoding/date overrides and strictness used |
| `header_date` | date, nullable | Original source date |
| `metadata` | JSON | Original header metadata and future format-specific information |
| `status` | constrained text | `processing`, `ready`, `ready_with_warnings`, `failed` |
| `imported_at`, `completed_at` | UTC datetime; latter nullable | Import lifecycle |
| `observed_start_at`, `observed_end_at` | UTC datetime, nullable | Min/max retained reported observation times |
| `source_row_count` | nonnegative integer | Nonblank, noncomment candidate data lines |
| `accepted_row_count`, `rejected_row_count` | nonnegative integers | Valid rows before deduplication vs rejected rows |
| `observation_count`, `duplicate_row_count` | nonnegative integers | Distinct observations vs exact repeated records |
| `network_count`, `located_observation_count` | nonnegative integers | List/map summaries |
| `warning_count`, `error_count`, `omitted_issue_count` | nonnegative integers | All diagnostics counted even when detail retention is capped |
| `error_summary` | nullable text | Import outcome, not a stack trace |

Compute reported duration as `observed_end_at - observed_start_at` in seconds. Do not store elapsed time as SQL `Time`. For summary exports these bounds are only the range of exported timestamps, not necessarily the scanner's real start/end times. Derive GPS coverage (`none`, `partial`, `all`) from located vs retained observation counts; do not store an independently mutable boolean.

SQLAlchemy reserves `metadata` on declarative models; use a Python attribute such as `source_metadata` mapped to that database column.

#### `mac_address`

- `id`: integer PK.
- `address`: canonical lowercase colon-delimited six-octet address, unique and not null.
- No SSID, permanent location, or session foreign key here.
- Validate syntax in the parser/service. Do not reject locally administered addresses; the samples include ad-hoc networks.

#### `session_network`

- `id`: integer PK.
- `session_id`: required FK to `scan_session`, cascade on session deletion.
- `mac_id`: required FK to `mac_address`; restrict deletion while referenced.
- `ssid`: required text, case-sensitive identity; `''` represents an empty exported SSID.
- Unique constraint: `(session_id, mac_id, ssid)`.
- Initially calculate first/last seen, counts, and radio summaries in grouped queries. Add cached summaries only after profiling, with a rebuild operation and explicit invariants.

#### `observation`

| Field | Type / rule | Purpose |
|---|---|---|
| `id` | integer PK | Sighting identity |
| `session_network_id` | required FK, cascade on parent deletion | Session, MAC, and SSID obtained through parent |
| `observed_at` | nullable UTC datetime | Reported timestamp; unknown is not import time |
| `source_line_number` | positive integer | First retained occurrence in source file |
| `record_fingerprint` | required SHA-256 text | Exact record key, versioned by parser |
| `occurrence_count` | positive integer, default 1 | Number of identical source rows represented |
| `latitude`, `longitude` | nullable numeric degrees | Signed WGS84 scanner coordinates |
| `location_status` | constrained text | `valid`, `missing`, `invalid` |
| `network_type` | nullable text | Preserve `BSS`, `ad-hoc`, or future source value |
| `snr_raw`, `signal_raw`, `noise_raw` | nullable integers | Source-reported triple, including unusual values |
| `signal_status` | text | `reported`, `unavailable`, `unknown` |
| `signal_unit` | text | `netstumbler_raw` initially; never label these values dBm without evidence |
| `source_name` | nullable text | NetStumbler Name field; do not infer meaning |
| `flags_raw`, `channel_bits_raw` | nullable text | Preserve zero padding/source representation |
| `beacon_interval_raw`, `data_rate_raw` | nullable integer | Preserve source values; derived units require format verification |
| `channel` | nullable integer | LastChannel when valid |
| `raw_fields` | JSON | Original 13 source fields / future source-specific record data |

Constraints:

- Unique `(session_network_id, record_fingerprint)`.
- Latitude and longitude must be both NULL or both non-NULL.
- Latitude range `[-90, 90]`, longitude range `[-180, 180]`; reject NaN/infinite values before storage.
- `location_status = valid` iff both coordinates are non-NULL.
- Positive `occurrence_count`; no fabricated zero/default coordinates.
- No duplicated `session_id`/`mac_id` on observation in the MVP; avoid inconsistent foreign-key combinations.

A future adapter lacking timestamps can set `observed_at = NULL`; NetStumbler MVP treats missing/unresolvable date/time as an essential-data error unless the user supplies an explicit override. A future adapter supplying source time ranges should retain them in raw metadata until a documented normalized interval extension is added.

#### `import_issue`

- `id`, `session_id` FK with cascade, optional `line_number`.
- `severity` (`warning` or `error`), stable `code`, safe human-readable `message`.
- Optional short escaped source excerpt, length-capped; full original stays in private source storage.
- Store at most a configurable number of detailed issues (default 1,000), but count all issues and report the number omitted. Avoid an unbounded error table for garbage files.

### 5.3 Relationships

```text
scan_session 1 ── * session_network * ── 1 mac_address
                         │
                         1
                         │
                         *
                    observation

scan_session 1 ── * import_issue
```

Session removal, if added later, deletes its networks/observations/issues and private source file, but does not remove MACs referenced by other sessions. Do not expose a destructive web endpoint in the MVP unless specifically requested.

### 5.4 Initial indexes and migration policy

- Unique indexes above provide core identity lookups.
- `scan_session(status, observed_start_at)` for completed-session browsing.
- `session_network(mac_id, session_id)` for global MAC history.
- `session_network(ssid)` for exact/prefix lookup; arbitrary substring searches may scan and need later optimization.
- `observation(session_network_id, observed_at)` for details/aggregation.
- Initial partial geographic index on `(latitude, longitude)` for rows with valid coordinates; inspect SQLite query plans. A B-tree is not a true two-dimensional spatial index.
- Add SQLite R*Tree or move to PostGIS only when measured viewport queries justify it.

Alembic migrations are authoritative. Generate `create_database.sql` from the initial SQLite migration as a documented fresh-database snapshot, including schema version handling, and test that schema creation by either documented path is consistent. Future upgrades use Alembic, not rerunning the snapshot. Prefer documenting Alembic as the sole normal installation command.

The user confirmed a fresh database: M2 creates the new schema through the initial Alembic migration, without a legacy data-conversion path. Future upgrades still use migrations. Never silently overwrite an existing database or drop unrelated tables. Use Python `date`/`datetime`/`float` annotations rather than strings for typed columns. SQLite needs an explicit UTC serialization convention and tested UTC restoration on reads; `DateTime(timezone=True)` alone does not guarantee timezone-aware round trips.

## 6. Parser and import contract

### 6.1 Module boundaries

```text
main.py                         # thin ASGI entry point; no parsing on import
wardriving/
  __init__.py
  app.py                        # create_app(settings), routes/templates setup
  config.py                     # DB path, storage, limits, tile config
  db.py                         # engine/session lifecycle, SQLite pragmas
  models.py                     # ORM schema only
  cli.py                        # init/check DB, import, inspect session
  parsers/
    base.py                     # typed metadata/record/issue contract
    registry.py                 # format detection and capability listing
    netstumbler_text.py
    netstumbler_ns1.py           # explicit unsupported capability until implemented
    wigle_csv.py                # scaffold only
    kismet.py                   # scaffold only
  services/
    imports.py                  # transaction, idempotency, aggregates
    queries.py                  # shared list/map/detail queries
  web/
    routes_pages.py
    routes_api.py
    schemas.py                  # request/response DTOs, not ORM objects
  templates/
  static/
    css/app.css
    js/map.js
migrations/
tests/
  fixtures/                     # tiny synthetic edge cases
  test_parsers_*.py
  test_models.py
  test_imports.py
  test_api.py
  test_map.py
  test_browser.py
docs/
  implementation-plan.md
  formats.md
  operations.md
```

During refactoring, keep temporary imports/wrappers for existing `from main import ...` tests where helpful. Remove them only in an explicit cleanup task after replacing obsolete tests. Keep exactly one source of truth for ORM classes; a root `models.py` compatibility re-export must not define a second model set.

### 6.2 Adapter interface

Define typed dataclasses or equivalent lightweight domain types, independent of FastAPI/SQLAlchemy:

- `FormatProbe`: adapter ID, confidence, variant, supported/not-supported, reason.
- `SessionMetadata`: creator, format, date, source metadata, parser version.
- `ParsedObservation`: canonical MAC/SSID, optional timestamp, parsed fields, raw fields, physical source line.
- `ParseIssue`: severity, code, line, safe message.
- `ParseEvent`: metadata update, observation, or issue.

Adapters expose a bounded-content `sniff(prefix_bytes)` and a streaming `parse(binary_stream, options)` iterator. Metadata updates are needed because date headers may occur during a file. The service consumes the events; the parser never opens the database or prints to stdout. Parser unit tests use in-memory byte streams.

A registered scaffold must report **unsupported**, never produce a successful empty session. Unsupported binary `.ns1` is detected before text decoding where feasible; never run it through the text parser as a fallback. Conflicting/unknown probes produce a clear format error. Explicit CLI format selection cannot bypass validation.

### 6.3 NetStumbler text behavior

1. Detect `$Creator`/`$Format` and expected columns by content; accept both supplied format variants. Preserve the distinction between summary and detailed exports.
2. Read headers by key, not line number. Support blank/comment lines and repeated recognized date headers. Keep physical line numbers in diagnostics.
3. Split records on tabs with quote handling disabled unless a verified export specification requires it. Spaces inside SSIDs are not delimiters.
4. Require 13 fields for supported variants. Unknown extra/missing columns are diagnosed, not silently shifted. Cap line length and records per import in settings.
5. Remove only the field's outer NetStumbler wrapper and defined formatting padding; do not use a regex that stops at the first closing parenthesis inside an SSID. Document the exact padding rule with tests, including `DDGuestWiFi  ` from the sample. Preserve raw fields where the export makes whitespace ambiguous.
6. Canonicalize/validate MACs. Preserve SSID case, punctuation, empty strings, and content. Empty display label is “Empty/hidden SSID”; the export alone cannot prove why it is empty.
7. Parse hemispheres to signed decimal degrees: `N/E` positive, `S/W` negative. This export already uses decimal degrees, not degrees/minutes conversion.
8. For this adapter, the pair `(0, 0)` is a missing-fix sentinel: store both coordinates NULL and status `missing`. Do not globally forbid genuine `(0, 0)` from future formats, or reject a point merely because one component is zero.
9. Missing or invalid coordinates do not discard an otherwise valid observation. Set both NULL, mark location status, and record a warning for malformed/out-of-range values.
10. Combine `$DateGMT` with `HH:MM:SS (GMT)` as UTC. Never use filename dates, server timezone, or upload time as an implicit replacement.
11. For midnight: explicit new date headers take priority. Without a date update, infer next day only for a documented near-midnight transition (e.g. previous time >= 23:00, next <= 01:00), emit a warning, and test it. Other backward times remain on the current date with an out-of-order warning; do not advance a day for every backstep. Undated/multi-day ambiguous files require an explicit override or a useful error. Never claim this heuristic resolves all exports.
12. Preserve signal triples. Flag the observed `-32618` signal/noise pattern as unavailable for display, preserving raw values. Other suspicious values remain unknown with diagnostics; do not invent a physical conversion or security label.
13. Flags/channel bitmasks may be decoded as hexadecimal into derived values only with tests; raw strings remain authoritative. Do not guess data-rate/beacon units.
14. Default to strict UTF-8 decoding with optional BOM. Offer an explicit encoding override (such as Windows-1252) for old exports and record the chosen encoding. Do not silently decode with replacement or fall back to an encoding that changes identity invisibly.
15. Missing header/date or invalid essential identity/time fields produce clear errors. Invalid optional radio fields can be retained raw with NULL parsed fields and warnings.

### 6.4 Exact duplicate policy

For NetStumbler text, serialize a versioned structure containing the original 13 parsed source-field strings **and the resolved UTC observation timestamp**, using fixed UTF-8 encoding and JSON serialization settings, then SHA-256 it. The resolved timestamp includes the effective header/inferred date: identical clock-time rows on different days must not collapse. Exclude physical line number and line-ending bytes. Preserve raw values in the fingerprint even when normalization sets coordinates to NULL or marks signal unavailable.

Within the same session-network:

- Matching fingerprints and matching serialized fingerprint inputs increment `occurrence_count`.
- A different resolved timestamp, location, signal triple, or any other source field creates another observation.
- A digest match with different serialized fingerprint inputs is a fatal collision/invariant error, not permission to discard data.
- Do not use Python's process-randomized `hash()` or an in-memory global set as the persistence rule.

Counts after a successful import:

```text
source_row_count = accepted_row_count + rejected_row_count
accepted_row_count = observation_count + duplicate_row_count
accepted_row_count = sum(observation.occurrence_count)
network_count = count(session_network)
located_observation_count = count(observation where location_status = 'valid')
```

A row with valid identity/time but invalid optional coordinates is accepted with a warning. Warnings are not rejected-row counts. Repeated network sightings are not labeled “duplicates” in the UI.

### 6.5 Import lifecycle and recovery

Use one shared import service for CLI and HTTP:

1. Stream input to a server-generated temporary private path while calculating SHA-256 and enforcing the byte limit. Never trust filename, extension, MIME type, or client-provided size. No archive extraction in MVP.
2. Detect a supported format. Reject unsupported/oversized/unreadable input without creating a completed session; remove temporary files.
3. Look up/reserve the unique file hash. A ready session returns its existing ID; a processing session returns “in progress”; a failed session requires explicit retry. Database uniqueness resolves races. Changed parser/options do not silently reprocess a ready session; successful-session reprocessing is a deferred explicit maintenance operation, not a second upload.
4. Move the original into private content-addressed storage and create/update a `processing` session. Filesystem and SQLite are not one atomic transaction: document crash windows and provide orphan-temp/source cleanup.
5. Parse and persist in one bounded import transaction, batching SQL operations without committing partial observation batches. Upsert MACs/session-networks and enforce all unique constraints in the database. Avoid one commit or one SELECT per source row.
6. Persist capped diagnostics and calculate final counts/time bounds from retained observations. If there are accepted rows, atomically publish `ready` or `ready_with_warnings` with the data.
7. On fatal failure, roll back all newly imported networks/observations/MACs in that transaction. In a separate transaction mark the reserved session `failed` and retain bounded diagnostics. Never expose incomplete data through list/map APIs.
8. Empty/header-only files and files with zero accepted rows are failures. Strict mode rolls back on any rejected row or error; warnings alone are permitted unless a separate warnings-as-errors option is requested.
9. On process startup, handle stale `processing` sessions left by a crash under the single-process assumption: mark failed with an interrupted-import reason and offer explicit retry. Do not silently replay files or erase a ready session.

MVP uploads are synchronous with explicit size limits: no fake `202 Accepted` job API and no unreliable in-process fire-and-forget tasks. Run blocking work in a sync endpoint/threadpool; never block the async event loop. Configure one importer at a time, a finite wait/busy response, one application process for MVP, and test two competing uploads. A slow import can outlive a client connection; retries must resolve by hash. If benchmarks exceed acceptable request duration, keep the browser limit conservative and use the CLI with an explicit configured size limit for larger files first. Introduce durable queued jobs only if long-running browser imports become a real requirement; cumulative database size alone does not justify a worker.

## 7. Web UI and API contract

### 7.1 Minimum screens

**Sessions (`/sessions`)**

- Upload control, session name, format, reported time range, import status.
- Network count, retained observation count, source-row count, exact duplicates, and GPS coverage.
- Search/filter by session and date; pagination.

**Session detail (`/sessions/{id}`)**

- Import metadata, diagnostics, count definitions and reported-time caveat.
- Network list: SSID, MAC, first/last reported time, observation count, located count, channels.
- Paginated observation details for a selected network.
- Map tab only useful when at least one located observation exists.
- No-GPS sessions default to the list with “No GPS locations in this session”; never place a marker at the Gulf of Guinea or borrow a position from another session.
- Mixed sessions show both lists and their located subset on the map.

**Map (`/map`)**

- OSM basemap, session selector, time filter, SSID/MAC search, legend, loading/error/empty states.
- Located sightings only; popups include escaped SSID, MAC, session link, UTC reported time, and source signal units/status.
- Label points as “Observed here,” not “Router location.”
- Fit to a selected session's valid bounds. If there are none, show the empty state rather than calling fitBounds on an empty set.
- Cap bounds used for the Leaflet Web Mercator display near the poles without altering stored geographic coordinates; warn if valid source points cannot be displayed by that projection.

**MAC history (`/macs/{id}`)**

- All sessions and SSIDs reported for the address, including no-GPS sessions.
- Optional link to the map filtered to that MAC. Do not overwrite history with the newest SSID.

### 7.2 Marker semantics

Default map: one representative located observation per **session-network**, not one marker per SSID or one global marker per MAC.

For the current filters and viewport:

1. Filter completed-session observations by time, session, identity, valid GPS, and bounding box.
2. Group by session-network.
3. Select the earliest reported located observation in that filtered set, ties broken by observation ID (NULL time last).
4. Return its actual coordinate/time plus the group's matching retained observation count.

This represents “a sighting within this view,” not a centroid or inferred AP position. Moving the viewport may change the representative point. State this in API documentation. An optional observation mode shows all retained located observations subject to the same bounds/cap. Cluster overlapping returned markers in the browser; clustering is presentation, not stored deduplication.

For a future global “one point per AP” view, explicitly decide how sessions and changing locations should combine. Do not hide that policy inside the initial query.

### 7.3 Suggested endpoints

Prefix JSON endpoints with `/api` and define typed responses before implementing JavaScript.

| Endpoint | Contract |
|---|---|
| `GET /api/formats` | Supported formats and explicitly unsupported scaffolds |
| `POST /api/imports` | Multipart file plus allowed options; synchronous result with session ID, status, counts, bounded issues and `already_imported` |
| `GET /api/sessions` | Paginated completed sessions; optional status filter for import management |
| `GET /api/sessions/{id}` | Metadata, counts, GPS coverage, valid bounds, warning summary |
| `GET /api/sessions/{id}/issues` | Paginated retained diagnostics and omitted-detail count |
| `GET /api/sessions/{id}/networks` | Paginated session-network summaries and search |
| `GET /api/networks/{id}/observations` | Paginated retained observations, including NULL locations |
| `GET /api/macs/{id}` | Global address and paginated/linkable session-network history |
| `GET /api/map` | GeoJSON FeatureCollection with validated bbox/filter/mode and bounded features |
| `GET /health` | Minimal liveness; do not disclose paths or source content |

HTTP rules:

- New import: `201`; exact re-upload of a ready session: `200` and same ID.
- Busy/in-progress/failed-retry-required: `409` with a stable error code and applicable session ID.
- Oversized upload: `413`; unknown/unsupported format: `415`; invalid content/no accepted rows: `422`.
- Ready-with-warnings is still a successful import. Fatal errors must not return a successful empty session.
- Missing resources: `404`. Bad bbox/filters: `422`. Do not expose SQL errors or filesystem paths.
- List pagination: default 50, max 200, explicit stable sort and total count. An offset strategy is sufficient initially; add cursors if needed.
- Times are ISO-8601 UTC with `Z`; distinguish unknown values from zero/empty labels.

Map contract:

- Bbox order: `west,south,east,north`. GeoJSON coordinates: **`[longitude, latitude]`**, never the reverse.
- Require a finite valid bbox and enforce a maximum feature limit (initially 5,000).
- Support a wrapping antimeridian bbox (`west > east`) using two longitude ranges; reject invalid latitude ordering. Test longitude-boundary behavior.
- Return `matched_count`, `returned_count`, and `truncated` alongside `features`. When capped, order deterministically and tell users to zoom/filter; do not imply an incomplete map is complete.
- Count and selection use exactly the same filters. In network mode, count groups, not underlying observations.
- Debounce viewport requests and cancel/ignore stale responses. Do not download the entire database to the browser.
- Use parameterized SQL; allowlist sort/filter field names. Define inclusive start/exclusive end time ranges consistently.

### 7.4 Map service and upload safety

- Display visible “© OpenStreetMap contributors” attribution and the tile provider's required attribution.
- Public OSM tiles are not an unlimited production/offline service. Follow the current provider policy, preserve required attribution/referrer behavior, and do not bulk-download/prefetch tiles. Configure another provider for larger traffic or offline needs.
- Explain that external tiles disclose the viewed map area/IP to the provider. Do not put SSIDs/MACs in tile URLs.
- SSIDs, filenames, source names, and diagnostics are untrusted. Use template autoescaping and DOM `textContent`; never concatenate them into popup HTML.
- Bind to `127.0.0.1` by default. Require auth/TLS before nonlocal exposure. Restrict hosts and same-origin write requests (CSRF/Origin checks as appropriate); do not enable wildcard CORS. A local service should not accept arbitrary cross-site uploads.
- Keep uploaded sources and the database outside the static directory, with restrictive filesystem permissions. Never execute uploads or shell out with their filenames.
- Privacy: do not automatically publish scan records or log full SSID/MAC/location payloads. Samples contain actual identifiers; review permission/redaction before redistributing them publicly.

## 8. Milestones and small implementation tasks

Work in dependency order. Each numbered task below should be a focused coding-model assignment/PR with tests. Do not ask a lighter model to implement the entire milestone in one pass.

### M0 — Agree on contracts and fixture baselines

Dependencies: none. No application behavior changes.

Implementation progress: source contracts are documented in `docs/formats.md`; six fabricated fixtures and `tests/test_fixture_baselines.py` establish literal baselines; `requirements-dev.txt` supplies pytest. Map sighting semantics are an explicit implementation default in `docs/decisions.md`. The user confirmed starting with a fresh database, resolving the remaining migration question. M0 is complete; original application code and schema are unchanged.

Validation: `.venv/bin/python -m pytest -q tests/test_fixture_baselines.py` passes 15 tests; `.venv/bin/python -m pytest -q` passes all 27 tests, including the original 12. The synthetic-only command documented in `docs/formats.md` passes 12 tests without reading private scans. Next task: M1.1, parser domain types and content-based format detection; do not treat the M0 source-inspection helpers as production parsing code.

1. Review the confirmed retention/locality/scope choices in `docs/decisions.md`; record any further answers/defaults for section 3 and explicitly settle map semantics. Do not reopen confirmed choices without a concrete reason.
2. Document the two text variants and measured counts in `docs/formats.md`. Create a small reproducible fixture-statistics test/helper without copying production parser logic into expected-value assertions.
3. Add tiny synthetic fixtures for repeated identical rows, changing time/signal/location, SSID changes, empty SSID, no GPS, and mixed GPS.
4. Decide whether any existing user database must be migrated. Record baseline test command and dependencies; add pytest to development requirements.

Acceptance:

- Existing 12 tests still pass.
- Count expectations are checked in, not recalculated from the new implementation under test.
- Open decisions are visible and defaults are explicit.

### M1 — Extract and harden NetStumbler parsing

Dependencies: M0.

Implemented: typed parser events/options, bounded content detection, streaming text parsing, coordinate/time/SSID normalization, raw-field retention, versioned fingerprints, encoding/date overrides and diagnostics. `main.py` now delegates to the parser; the obsolete deque algorithm and its duplicated test were removed. Legacy `Record`/`Session` helpers remain temporarily for compatibility, not as the ingestion path. Validation: all 40 tests pass, including public-parser fixture counts and CLI checks. Next milestone: M2 schema/migrations; parser output is not yet persisted.

1. Add package skeleton, parser event types, error codes, and registry with NetStumbler text detection. Tests for extensionless files and rejected unknown/binary files.
2. Extract header/tab/wrapper parsing from `main.py`. Preserve the CLI entry behavior temporarily; make parser functions independent of ORM/printing.
3. Implement coordinate, identity, timestamp, encoding, and radio parsing with raw-field retention. Add edge-case tests in small groups.
4. Add exact-record canonicalization/fingerprints and metadata variants. Do not perform MAC/SSID-only observation filtering.
5. Replace tests that duplicate the old deque algorithm with tests of the public parser contract. Keep a regression assertion that the full no-GPS file has 197 session-network identities, not 197 observations.

Acceptance:

- Parser emits 44, 1,362, and 200 accepted observation events from the respective fixtures before persistence deduplication.
- All full no-GPS coordinates normalize to NULL; GPS sample west longitude is negative.
- Changing SSID/time/location/signal survives parsing.
- Headers need not be line four; nested parentheses/punctuation/CRLF/BOM/blank lines work according to the documented contract.
- Invalid rows produce line-numbered diagnostics, not traceback-only failures.
- Empty, single-record, missing-date, out-of-order, midnight, invalid MAC/coordinate, encoding override, and sentinel-signal cases are covered.

### M2 — Implement schema, migrations and real database tests

Dependencies: M0 and the M1 domain contract; can overlap parser hardening after that contract is stable.

Implemented: five typed ORM models in `wardriving/models.py`, named constraints/indexes, UTC round-trip and finite-coordinate types, engine/session helpers with SQLite pragmas, initial Alembic revision `0001`, generated `create_database.sql`, schema diagram, and `python -m wardriving.cli init-db PATH`. Root `models.py` is now a compatibility re-export only. Initialization refuses nonempty unversioned databases; repeated upgrades preserve data. Added `error_count` and `omitted_issue_count` to support the already-planned capped-diagnostics contract.

Validation: 69 database tests across in-memory/file SQLite and migration-specific cases; all 107 suite tests pass. Tests check commit/reload, identity/history, UTC conversion, coordinate/status/count/FK constraints, cascades/restriction, rollback, schema/ORM agreement, SQL snapshot equivalence, disposable downgrade/upgrade, and initialization safety. CLI fresh/repeated initialization and deterministic snapshot regeneration were also verified using temporary files. No user database or original scan was created/modified/deleted. Next: M3 shared transactional importer; no captures are persisted by the current inspection CLI.

1. Implement the five ORM models with accurate types and constraints. Add engine/session helpers and SQLite pragmas.
2. Add the initial Alembic migration and clean-database initialization command.
3. Replace `tests/test_db.py` with actual create/insert/commit/reload/rollback/constraint tests. Test both in-memory unit DBs and a file-backed DB where WAL/locking matters.
4. Update `db_diagram.md`, README schema overview, and generated `create_database.sql`; document a single authoritative migration workflow.

Acceptance:

- A fresh database is usable after the documented command.
- Duplicate canonical MAC and duplicate session/MAC/SSID are blocked by the DB.
- A MAC can appear across sessions and with multiple SSIDs without overwriting prior records.
- FK cascades, nullable-coordinate checks, unique fingerprints, and UTC round trips are tested.
- Schema snapshot and migration agree; no automatic deletion of existing user data.

### M3 — Build transactional import service and CLI

Dependencies: M1 + M2.

Implemented: `wardriving/services/imports.py` shares typed import options/results across CLI and future HTTP. Sources stream into private hashed storage with byte limits; a POSIX cross-process nonblocking lock serializes import/recovery/cleanup. Imports reserve a hash-unique session, persist bounded batches in one transaction, check fingerprint inputs before collapsing exact repeats, aggregate counts/time bounds, and publish ready status atomically. Strict/fatal/persistence failures roll back new data while retaining failed-session diagnostics/originals. Explicit retry reuses the session ID and replaces attempt diagnostics/options. Interrupted imports are recovered under the same lock; cleanup removes generated orphan files only. `wardriving.cli` now exposes `import`, `inspect-session`, `recover-imports` and `cleanup-storage`, with JSON output and documented defaults in `docs/operations.md`. The parser now diagnoses optional radio integers outside SQLite's signed 64-bit range instead of allowing persistence failure.

Validation: 36 service/CLI tests; all 143 tests pass. Coverage includes all sample counts, batch-boundary repeats, changed measurements, shared MACs across distinct sessions, strict/best-effort/capped warnings, explicit encoding/date retry, collision/failure rollback, thread/process competition, a process crash after actual writes followed by recovery/retry, cleanup, and bounded SQL/commit counts. Only temporary test databases/storage were used; original scans remain unchanged. Next: M4; no web server or UI is implemented yet.

Implementation clarifications: the busy lock is acquired before staging, so competing imports return `busy` without first hashing the competing source or attaching a session ID. Service startup/each import recovers stale processing sessions only while owning that lock. POSIX local filesystem support is explicit; Windows/network-share locking is deferred. Successful-import count identities apply only to ready results; failed results retain attempted row counts but no published observations. Successful-session reprocessing and historical attempt logs remain deferred.

1. Implement private source storage, streamed size/hash checks and session reservation; test path traversal filenames, repeated files and unsupported formats.
2. Implement MAC/network upserts, exact observation deduplication, occurrence counts, and grouped summaries inside the import transaction.
3. Implement diagnostics limits, strict/best-effort behavior, failure rollback, retry rules and interrupted-import recovery.
4. Add `python -m wardriving.cli import PATH` with `--format`, `--encoding`, explicit date override, `--strict`, and an explicit failed-import retry option. Output a concise human report; optional JSON output should use the same result DTO as HTTP.
5. Add end-to-end importer fixture tests and operation/query-count checks to catch per-row commit/lookup behavior.

Acceptance for each fixture imported into a fresh DB:

| Fixture | Session networks | Observations | Exact repeats collapsed | Located observations | Reported span |
|---|---:|---:|---:|---:|---:|
| GPS text | 44 | 44 | 0 | 44 | 79 s |
| Full no-GPS | 197 | 1,313 | 49 | 0 | 518 s |
| No-GPS subsample | 48 | 180 | 20 | 0 | 217 s |

Additional gates:

- Sum of occurrence counts equals accepted source rows.
- Reimporting the same bytes, even under a new filename, returns the same session without extra data.
- The full no-GPS file and its subsample are different files/sessions; shared MACs reuse global MAC rows, but observations do not deduplicate across sessions.
- Synthetic failures leave no partial observation/network data or newly leaked MAC rows.
- Retrying a failed import works only via the documented explicit path.
- Two competing imports cannot create duplicate sessions or hang indefinitely.

### M4 — Add HTTP API and upload/list pages

Dependencies: M3.

Implemented: `create_app(Settings)` and lifespan-managed engine/import-service startup; thin `main.py` ASGI entry with print-only inspection compatibility moved to `wardriving/inspect.py`; request-scoped SQLite read snapshots; shared paginated read queries and explicit Pydantic DTOs; API capability/upload/session/issue/network/observation/MAC-history endpoints; server-rendered upload/list/detail/diagnostic/history pages with local CSS. Startup requires an already migrated database and recovers stale imports under the existing lock without disturbing a live CLI importer. No schema changes or automatic initialization were introduced.

Uploads use the shared M3 service in a worker thread. HTTP controls include streamed total-body and source-file limits, multipart part/count limits, host validation restricted to loopback names, same-origin writes, double-submit CSRF, no wildcard CORS, generic error DTOs, template escaping and CSP/privacy headers. The default HTML list includes all import statuses for management; the API defaults to completed-only. Read scan contents remain ready-only. Pagination/filter/order and count semantics are documented in `docs/operations.md`; channel arrays are capped at 32 distinct values with an explicit truncation flag. `/openapi.json` provides schemas without CDN-backed docs.

Validation: 42 API/HTML integration tests; all 185 tests pass (one upstream Starlette HTTPX TestClient deprecation warning). Tests cover supplied fixture uploads, duplicate uploads, invalid/oversized/unsupported data, diagnostics and retry/date/encoding options, status visibility, filters/pagination/history, no/mixed GPS, safe HTML rendering, CSRF/origin/host checks, streamed body overflow without Content-Length, safe SQL errors, bounded query counts, startup recovery and live-import deferral, and nonblocking health/busy responses during import. A live Uvicorn localhost smoke test is also run against a temporary archive. No original samples were modified. Next: M5; no map endpoint or tile loading is implemented here.

UI checkpoint: list/session/network/history layouts now use the implemented schema; map work can proceed against these DTOs. M5 must preserve the read-only identity/history contracts and add a precise CSP allowance for the configured tile provider, not weaken script/form protections.

1. Implement `create_app`, settings injection, request-scoped DB sessions and thin root `main.py` ASGI entry. No database creation/import work at module import time.
2. Define response/request schemas and implement read endpoints with stable pagination, counts and filters.
3. Implement multipart upload route using the existing service, byte limits and outcome-to-status mapping. Add same-origin/host protections and safe error responses.
4. Build upload, sessions, session detail/network list, diagnostics and MAC-history pages. Plain HTML first; small progressive enhancement only as needed.

Acceptance:

- Both text variants import through HTTP and show correct summaries.
- No-GPS sessions are completely usable from list/detail pages.
- Invalid/oversized/unsupported/repeated uploads return the documented result and never show an empty successful session.
- Search results preserve SSID case/content and distinguish different MACs sharing an SSID.
- XSS strings in SSIDs/filenames/diagnostics render as text.
- CLI and HTTP imports exercise the same business logic.

### M5 — Implement bounded map API and Leaflet UI

Dependencies: M4. This is the second UI-design checkpoint; reconsider layout only after real session/network data can be browsed.

Implemented: `wardriving/services/map_queries.py` and typed `/api/map` FeatureCollections filter ready, valid-GPS observations before representative selection. SQLite window functions choose earliest matching reported time (NULL last), then observation ID, per session-network; observation mode returns distinct retained sightings. Query validation requires a finite bbox, handles antimeridian wrapping/seam aliases and inclusive geographic edges, and enforces a 5,000-feature hard cap with deterministic count/truncation metadata. Filters include session/MAC IDs, literal SSID/MAC search and inclusive-start/exclusive-end UTC times. No schema changes or imports are needed to use existing archives.

The `/map` page uses pinned local Leaflet 1.9.4 and MarkerCluster 1.5.3 assets, retained licenses and checksums. It adds paginated session choices, filter controls, safe text-only point popups, clustering/spiderfying, selection fitting, debounced/cancelled/version-guarded requests, no-GPS/error/loading/truncation states, and map links from located sessions/MAC history. Popups remain readable during viewport refresh and circle clicks do not inadvertently collapse spiderfied points. Polar coordinates remain unmodified in the API/DB and receive explicit projection warnings instead of fake marker positions. Custom/disabled tiles and a lower server feature cap are configurable. Only the configured map image origin is permitted by CSP; scripts/forms stay self-only. Map Referer behavior sends only origin to satisfy tile-provider policy without search/identifier leakage. Policy/privacy/attribution and optional browser setup are documented in `docs/maps.md`.

Validation: 42 map/API/asset tests plus 7 real Chromium/Uvicorn smoke tests. The normal suite passes 227 tests with 7 opt-in browser tests skipped; the browser suite separately passes all 7, and the combined browser-enabled run passes all 234 tests. One upstream Starlette HTTPX TestClient warning remains unsuppressed. Tests cover both sample variants, no/mixed GPS, filtered/tied/unknown-time representatives, identities across MACs/sessions, bbox/seam edges, deterministic caps/counts, invalid filters, nonready data, projection safety, precise tile CSP/config, checksum integrity, safe popups, coincident identities, stale-response rejection, tile/API errors and origin-only tile Referer. Browser tile requests are intercepted; none contact OSM. All archives used for tests are temporary and sample originals remain untouched. Next: M6; million-record latency and backup/restore/CI stabilization are not claimed complete.

1. Implement shared geographic filters, valid bounds, representative-observation selection and GeoJSON DTOs. Write database/API tests before frontend work.
2. Implement bbox validation, antimeridian handling, feature cap, matching counts and deterministic truncation. Test both network and observation modes if both ship.
3. Add pinned Leaflet/clustering assets, configurable tile layer, attribution, filters, safe popups, session bounds and request cancellation.
4. Add no-GPS/empty/loading/network-error/truncated-result UI states and browser smoke tests.

Acceptance:

- GPS fixture yields 44 located features in both initial modes; no-GPS fixtures yield zero.
- GeoJSON uses negative west longitude and `[longitude, latitude]` order.
- Mixed synthetic session lists every network but maps only valid located observations.
- Multiple observations for one session-network preserve history, with a deterministic representative in network mode.
- No implicit GPS borrowing across sessions or averaging of locations.
- Multiple SSIDs/MACs at one coordinate remain discoverable through clustering/details.
- The UI never fetches or renders unbounded database contents and clearly announces truncation.
- Visible attribution and safe SSID popup rendering are verified.

### M6 — Stabilize, document and benchmark the MVP

Dependencies: M5.

1. Add a complete temporary-directory smoke test: migrate DB, import all text fixtures, start/test HTTP routes, request map, inspect no-GPS list, repeat upload, simulate failed import/restart.
2. Add reproducible generated workloads at 10k, 100k, and approximately 1 million cumulative retained observations, spread across sessions with individual files within configured limits. Include realistic repeated MACs, SSID changes, mixed GPS coverage, and dense/sparse map regions; do not fill the benchmark with identical rows that deduplication removes. Measure import time, peak memory, file growth (including raw fields/originals), query plans, paginated-list/count latency, viewport latency and browser responsiveness. Record hardware and results; proposed local target is subsecond bounded viewport API responses, not an unverified guarantee. Keep the million-record benchmark opt-in rather than part of every unit-test run. Optimize queries/indexes first; evaluate SQLite R*Tree if viewport queries need it.
3. Test concurrent readers during import, busy responses, source cleanup and restoration from backup.
4. Write `docs/operations.md`: install/run/test commands, migration workflow, backup/restore, source retention, privacy, tile setup/policy, limits, retry behavior and known format caveats.
5. Remove obsolete parser/ORM compatibility wrappers and old misleading tests only after their replacement coverage passes.
6. Pin compatible dependencies, add lint/test CI, and document optional browser-test setup without making runtime depend on a browser framework.

Acceptance:

- Fresh-clone setup works using only documented commands and reviewed sample fixtures.
- Backup uses SQLite's backup API or a documented stopped-application procedure; copying only the main `.db` file while WAL is active is not presented as safe. Include private originals and configuration in backups.
- Restore preserves counts, history and map results.
- Test suite, migration checks, browser smoke tests and workload results are recorded.
- If realistic files are too slow for synchronous requests, retain conservative browser limits and document CLI import for larger files. Only plan a durable worker if long-running browser imports are actually needed. A million cumulative observations alone does not trigger PostgreSQL, workers, or enterprise deployment work.

### M7 — Scaffold other formats without pretending support

Dependencies: M1; recommended after M6 to keep the MVP focused.

1. Add capability entries/stubs for WiGLE CSV, Kismet database, and legacy Kismet exports, each with distinct variant/version expectations.
2. Document fixture requirements: source app/version, exported columns, timestamp/timezone semantics, GPS absence rules, radio units, SSID encoding, and session interpretation.
3. Add registry/API/UI tests proving unsupported adapters cannot import successfully.
4. Implement the highest-priority real adapter in a separate milestone only after fixtures and field mappings are reviewed; reuse import and query services unchanged where semantics permit.

Acceptance: users can see what is supported vs planned, and a stub never creates data.

### M8 — Optional NetStumbler `.ns1` support

Dependencies: M6, separately approved scope.

1. Investigate a trustworthy format specification or maintained library; review license, supported NS1 versions, binary safety and fidelity. Do not assume a dependency exists or the binary matches the provided text excerpt.
2. Determine whether it exposes per-sighting records or only station summaries. Preserve that provenance; do not fabricate observations to match text counts.
3. Build a read-only adapter with bounds checking, record/length caps, no execution, and corruption/truncation tests.
4. Compare against known-good exports from the same complete capture, with documented expected station/measurement counts and timestamp/unit mappings.
5. Enable the capability only after equivalence/safety tests pass. Otherwise retain a useful “Export as NetStumbler text first” message.

Acceptance: binary import has independently validated fixtures and documented limits; all text behavior remains unchanged.

## 9. Required regression matrix

Every behavior should be tested at the lowest useful layer, with a small number of end-to-end checks.

| Behavior | Parser | DB/service | API/browser |
|---|:---:|:---:|:---:|
| Supplied GPS/no-GPS/summary/detail fixtures | ✓ | ✓ | ✓ |
| Identical row vs changed signal/time/location | ✓ | ✓ | Counts/details |
| Same MAC across sessions; SSID changes within/across sessions | ✓ | ✓ | History/map |
| Same SSID on different MACs; empty SSID | ✓ | ✓ | Lists/popups |
| Exact file re-upload and race | | ✓ | ✓ |
| `(0,0)` missing vs one coordinate zero, southern/western points | ✓ | ✓ | GeoJSON |
| Invalid/partial coordinates, NaN/infinity | ✓ | ✓ | Excluded from map |
| Midnight, repeated date headers, unordered/unknown times | ✓ | ✓ | UTC display |
| CRLF/BOM/legacy encoding; punctuation/parentheses/whitespace | ✓ | ✓ | Safe display |
| Empty/single-row/truncated/malformed/oversized files | ✓ | ✓ | Useful errors |
| Unusual signal sentinel and unknown radio units | ✓ | ✓ | No fake dBm |
| Transaction rollback, crash/retry, constraints, UTC round trip | | ✓ | Status visibility |
| Malicious names, SSID HTML, cross-site upload, SQL filters | | ✓ | ✓ |
| Bbox boundary/wrap, caps, pagination, filter consistency | | ✓ | ✓ |
| Unsupported format scaffolds and binary input rejection | ✓ | ✓ | ✓ |
| Backup/restore and clean migration | | ✓ | Smoke test |

## 10. Handoff instructions for lighter coding models

Use this task format for each numbered milestone task:

```text
Task: Mx.y — short title
Read: docs/implementation-plan.md sections ..., relevant existing modules/tests
Prerequisites: exact earlier tasks that must already be complete
Modify: explicit allowed file/module list
Implement: one bounded behavior, using the approved types/contracts
Do not: redesign schema/API, implement deferred formats, or alter dedup/map policy
Tests: named fixtures and expected counts/edge cases
Run: explicit relevant pytest command, then the full suite
Done: summarize changed files, tests/results, and any unresolved decision
```

Working rules:

- Implement one contract boundary at a time; review schema and API changes before downstream tasks.
- Keep parser tests independent of DB and UI. Keep ORM code out of parsers and templates.
- Prefer readable helpers and explicit SQLAlchemy queries over generic plugin frameworks or a repository abstraction for every table.
- Never weaken a count assertion merely to make a test pass. Distinguish network counts, observations, occurrences, and exact duplicates.
- Do not add Redis, async DB, authentication systems, an SPA, or binary decoding incidentally.
- Run relevant targeted tests plus the full suite; report failures honestly.
- Preserve unrelated files and private scan data. The initial repository inspection found untracked `create_database.sql`, `db_diagram.md`, and `sample_data/`; do not delete or broadly stage them as cleanup.
- Finish each task with a short handoff describing interfaces established and the next dependency-ready task.

### MVP completion checklist

- [ ] Approved identity/retention/location/privacy decisions.
- [ ] Robust NetStumbler text parsing for both supplied variants.
- [ ] Enforced global MAC and per-session MAC/SSID uniqueness.
- [ ] Distinct observations preserved; exact duplicates counted without data loss.
- [ ] Atomic, idempotent CLI and browser imports with actionable diagnostics.
- [ ] No-GPS sessions browse correctly and never create map points.
- [ ] Located sightings display on an attributed OSM basemap with bounded queries.
- [ ] Cross-session MAC/SSID history is retained and readable.
- [ ] Migrations, regression tests, backup/restore and operating instructions work.
- [ ] Planned formats and `.ns1` are clearly labeled unsupported until implemented.
