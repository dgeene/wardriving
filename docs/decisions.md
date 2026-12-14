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

## Recommended defaults, not newly confirmed requirements

- FastAPI, SQLAlchemy, SQLite, Jinja2, and Leaflet; no SPA build system.
- Map markers represent reported sightings, not inferred physical AP locations.
- One uploaded scan file represents one session; exact re-upload returns the existing successful session.
- Keep original uploads privately for audit/reprocessing.
- Start with a configurable 25 MiB browser upload cap; this is separate from cumulative database capacity.
- One active importer; synchronous bounded browser uploads initially.
- NetStumbler text first; other-format scaffolds and optional `.ns1` later.
- Best-effort row handling with clear diagnostics, plus strict CLI mode.

No application code or database schema has been changed by recording these decisions. The remaining M0 fixture/contract work is still required before implementation milestones are considered complete.
