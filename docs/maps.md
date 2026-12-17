# Sighting map (M5)

## Using the map

Run the localhost server as described in the README, import a text capture, and
open `http://127.0.0.1:8000/map`. Located session details and MAC-history pages also
link to filtered maps. No database migration or scan reimport is needed for M5.

- The map uses Leaflet 1.9.4 and Leaflet.markercluster 1.5.3, served locally with
  their licenses and a checksum manifest under `wardriving/static/vendor/`.
- The default basemap is OpenStreetMap's standard raster tile service. Map visits
  load provider tiles; other list/detail pages do not.
- Session choices are paginated 50 at a time with name search. The UI never loads
  the entire session or observation inventory into the browser.
- Select a session to fit its valid numeric bounds. No-GPS sessions show an empty
  state and never fall back to coordinates from another session. Mixed sessions
  map only located observations while retaining complete lists.
- Filter by literal SSID/MAC substring, optional numeric MAC ID, and UTC timestamp
  range. Times accept aware ISO-8601 values; start is inclusive, end exclusive.
- Numbered clusters group returned points, not physical devices or unique SSIDs.
  Zoom/click to separate points; coincident points spiderfy at maximum zoom so
  different SSIDs/MACs/sessions remain discoverable.
- Point popups use DOM text nodes for untrusted names. They link to observation,
  session and MAC history and describe raw signal status/units without claiming
  NetStumbler values are dBm. A popup is a snapshot of the selected loaded point;
  viewport refresh does not turn it into an inferred AP location.
- Loading, no-match/no-GPS, API error, tile error and truncated-result states are
  explicit. API errors clear stale points. Tile failure does not hide sightings.
  Apply filters / Fit session can retry a failed request.

The Web Mercator basemap cannot display source latitudes beyond
`±85.0511287798066°`. The API/storage preserve those valid WGS84 coordinates.
The UI skips unprojectable markers, clamps **fit bounds only**, warns about the
projection and points users to lists. It never moves a polar sighting to a fake
marker coordinate. Session longitude extrema are not a shortest-arc fit: a
session straddling the dateline can initially fit widely; pan/zoom to the seam.
Viewport queries and marker world-copy display handle the antimeridian.

## Exact marker semantics

Default `mode=networks` returns one **actual observation per session-network**
(session/MAC/SSID), not one global point per MAC or SSID:

1. Filter ready/ready-with-warnings observations by valid GPS, requested viewport,
   session/MAC identity, name search and observation timestamp range.
2. Partition the matching rows by session-network.
3. Select earliest known reported time, ties by observation ID; NULL times sort
   last. Return that row's coordinates/time/radio data, never an average.
4. Include `matching_observation_count` for that group in this filtered viewport.

Moving the viewport can change the representative. A later measurement is not
lost merely because its session-network already appeared. `mode=observations`
returns all distinct retained observations, still capped, with each feature's
matching count equal to one. Exact repeated source rows affect `occurrence_count`,
not marker count. Cross-session observations never collapse together.

## GeoJSON API

```text
GET /api/map?bbox=west,south,east,north
```

Required `bbox` values must be finite, longitudes in `[-180,180]`, latitudes in
`[-90,90]`, and `south <= north`. Degenerate point/line boxes are allowed.
`west > east` means wrap across the antimeridian. Longitude/latitude boundaries
are inclusive; `-180` and `+180` are treated as the same seam on either boundary.
`-180,-90,180,90` requests the world, while equal west/east values are a meridian,
not a shorthand for the world.

Optional parameters:

| Parameter | Contract |
|---|---|
| `session_id`, `mac_id` | Positive existing IDs; both can be combined |
| `q` | Literal case-insensitive ASCII-style SQLite SSID/MAC substring, max 200 characters; not SQL/wildcard syntax |
| `start`, `end` | Aware ISO-8601 reported observation times; inclusive/exclusive respectively |
| `mode` | `networks` (default) or `observations` |
| `limit` | 1–5,000 (default 5,000), further reduced by the server cap |

Nonexistent resources are `404`; invalid parameters are `422`. Existing sessions
that are not ready produce no features. No-GPS filters never borrow other records'
locations. Unknown observation times remain NULL and are excluded by time ranges,
not replaced by upload time.

Response is a typed GeoJSON `FeatureCollection` plus:

- `mode`, effective `limit`, `matched_count`, `returned_count`, `truncated`.
- Point coordinates in **`[longitude, latitude]`** order.
- Feature ID equal to the chosen observation ID.
- Properties: observation/network/session/MAC IDs, SSID, address, session name,
  UTC time (or NULL), occurrence and matching-observation counts, channel, raw
  signal triple, source units/status.

Network mode counts groups, observation mode counts retained records. Network
features sort by session-network ID; observation features sort by observation ID.
A cap returns the deterministic first subset, **not** a complete census, random
sample, server cluster or spatially representative distribution. The UI announces
truncation and tells the user to zoom/filter. Counts and selection share identical
filters and one request-scoped DB read snapshot.

Feature counts are bounded; full SSID text is still preserved, so no fixed-byte
response-size guarantee is made. The SQL implementation uses bounded final
fetches and SQLite window functions, not per-feature lookups or Python grouping of
the whole DB. Count/window work may still scan many matching records. Million-row
latency and whether an R*Tree is warranted remain M6 benchmark questions.

Viewport refresh is debounced 200 ms. Pending requests are aborted and guarded by
version checks, including responses that arrive after cancellation. Changing
filters cancels old viewport requests and clears the prior points/popup. World
wrapping adjusts marker display longitude only; canonical API/storage coordinates
remain unchanged.

## Tile provider, attribution and privacy

| Environment variable | Default |
|---|---|
| `WARD_TILE_URL` | `https://tile.openstreetmap.org/{z}/{x}/{y}.png` |
| `WARD_TILE_ATTRIBUTION` | `© OpenStreetMap contributors` |
| `WARD_TILE_ATTRIBUTION_URL` | `https://www.openstreetmap.org/copyright` |
| `WARD_MAX_MAP_FEATURES` | `5000` (can be lowered to 1–5000) |

A URL must contain exactly one each of `{z}`, `{x}`, `{y}`; other placeholders,
credentials, fragments and templated hosts are rejected. Nonlocal URLs must use
HTTPS; local HTTP tile servers are permitted. Attribution is mandatory plain text
plus a validated link, not arbitrary HTML. A custom provider may require an API
key visible to browser clients and particular attribution/usage terms: configure
appropriate browser-safe credentials and credit all required data sources.

Only the configured tile **image origin** is added to the map page's CSP; scripts,
forms and other network connections remain self-only. The map uses
`strict-origin-when-cross-origin` Referrer-Policy so a provider receives a usable
origin Referer without private session/search query strings. Other pages keep the
same-origin policy. Tile URLs contain viewport tile coordinates, never SSIDs,
MACs, raw capture data or search parameters.

External tiles disclose the viewer's IP and viewed map area; this is stated on the
page before/alongside the map. The OSM public service is best-effort, not an
unlimited production/offline tile backend. Follow its current policy:
<https://operations.osmfoundation.org/policies/tiles/>. Keep visible attribution,
normal browser cache/Referer behavior, and no bulk downloading, offline prefetch,
cache-busting or provider proxy. Leaflet loads viewport tiles with zero extra tile
buffer and idle-only updates; there is no automatic country/route downloader.
Use a suitable provider if traffic or offline needs grow.

To render sightings without any external basemap requests:

```sh
WARD_TILE_URL='' .venv/bin/python -m uvicorn main:app \
  --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

This disables the tile layer; it does not provide an offline basemap. Local
vendored JS/CSS still renders sightings. No scan data is published automatically.
Continue using `--no-access-log` to avoid logging private filter query strings.

## Verification

Normal tests (no browser/external tiles):

```sh
.venv/bin/python -m pytest -q tests/test_map.py
.venv/bin/python -m pytest -q
```

Optional browser setup/run:

```sh
.venv/bin/python -m pip install -r requirements-browser.txt
.venv/bin/python -m playwright install chromium
WARD_RUN_BROWSER_TESTS=1 .venv/bin/python -m pytest -q tests/test_browser.py
```

Some systems also need Playwright's documented OS/browser dependencies. Browser
packages are development-only and not runtime requirements. The suite starts a
real localhost Uvicorn server against a temporary archive and intercepts all tile
traffic with a tiny test image or deliberate failure. It never contacts OSM or
another external provider. Tests cover ready/no-GPS selection, attribution/CSP
and Referer behavior, safe popups, overlapping identities, API errors/truncation,
late-response rejection, polar coordinates and tile failure. Without opt-in, the
browser tests are explicitly skipped. Tests requiring `sample_data/` still need
the supplied private fixtures; those originals are never modified or staged.
