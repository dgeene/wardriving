# Project decisions

This record distinguishes user-confirmed requirements from implementation recommendations. See [implementation-plan.md](implementation-plan.md) for schema, contracts, and milestones.

## Confirmed by the user

### D1 — Preserve observation history

Preserve distinct observations beneath each unique session/MAC/SSID entry. The user accepted this recommendation as the best option.

Consequences:

- A session list shows one entry per MAC/SSID combination without losing later sightings.
- Different times, locations, signals, or other source measurements remain separate observations.
- Exact repeated records may share one stored observation with an occurrence count, as specified in the plan.
- A global MAC row does not own a single mutable SSID or location.

### D2 — Private localhost application

The application is for private localhost use.

Consequences:

- Bind to loopback by default and plan for one user.
- No account system, multi-tenancy, public deployment, or LAN access is required for the MVP.
- Keep ordinary upload safety, safe rendering, host/origin protections, private file storage, and backups. Localhost does not make imported text trustworthy.
- Revisit authentication and deployment security only if access scope changes.

### D3 — Hobby-scale dataset

Expected scope is thousands of records, potentially around one million; country-wide collection is not a goal.

Consequences and planning assumptions:

- Treat approximately one million cumulative retained observations across sessions as an upper-range benchmark target, not a hard limit or a confirmed single-file requirement.
- Individual scan-file sizes are not yet specified.
- SQLite remains the recommended database. This volume alone does not justify PostgreSQL/PostGIS, Redis, or background workers.
- Use streaming parsing, batched database operations, indexes, paginated lists, and bounded map responses.
- Benchmark representative data at 10k, 100k, and approximately 1 million observations; run the largest benchmark on demand.
- Try query/index improvements and, if needed, SQLite R*Tree before introducing another database service.
- Prefer CLI imports for unusually large files if they exceed comfortable browser request durations.

### D5 — Start with a fresh database

The user confirmed: start fresh. No legacy database migration or data conversion is required for M2. Create a new SQLite database using the initial Alembic migration; future schema changes still use migrations.

This is not permission to delete unrelated files or silently overwrite a database encountered at the configured path. Original scan files remain untouched.

## Implementation defaults adopted for M0

These are explicit development defaults, not additional answers attributed to the user.

### D4 — Map sightings, not estimated AP positions

Map markers represent reported sighting coordinates, not inferred physical AP locations. Records with no valid GPS stay in lists only; do not fill coordinates from another observation/session. The initial map groups by session-network as specified in the plan. AP-location estimation remains out of scope. Revisit only if the user requests different semantics.

### D6 — Source-format contract

`docs/formats.md` records observed formats, literal sample counts, and the explicit SSID padding policy for M1. Preserve raw fields and remove at most one ASCII padding space at each end of a parenthesized SSID; do not trim arbitrary SSID content. M0 fixture tests inspect source data only and do not claim the legacy parser already follows this contract.

## Other recommended defaults, not newly confirmed requirements

- FastAPI, SQLAlchemy, SQLite, Jinja2, and Leaflet; no SPA build system.
- One uploaded scan file represents one session; exact re-upload returns the existing successful session.
- Keep original uploads privately for audit/reprocessing.
- Start with a configurable 25 MiB browser upload cap; this is separate from cumulative database capacity.
- One active importer; synchronous bounded browser uploads initially.
- NetStumbler text first; other-format scaffolds and optional `.ns1` later.
- Best-effort row handling with clear diagnostics, plus strict CLI mode.

M0 now supplies format documentation, six fabricated fixture files, literal source-data regression tests, and development test requirements. The original application code and schema remain unchanged. The fresh-database decision resolves the remaining M0 migration question. M1 parser work is next; M2 will initialize a new database rather than convert a legacy schema.
