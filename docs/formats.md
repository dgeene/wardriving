# Scan formats and fixture contracts

## Status and scope

M0 establishes input facts and regression fixtures. M1 implements streaming parsing in `wardriving/parsers/`; `main.py` delegates to it for print-only inspection. M3 implements transactional persistence and exact-record deduplication in `wardriving/services/imports.py`; see [operations.md](operations.md) for CLI usage and limits. Parser events include metadata updates, observations, and structured issues; callers must treat fatal issues as import failures even if earlier observations were emitted.

Limits default to 65,536 bytes per line and 1,000,000 candidate records. Detection inspects at most 65,536 prefix bytes. Supported encoding overrides are UTF-8 (with optional BOM), ASCII, Windows-1252, and Latin-1. The date override supplies an absent date; explicit source headers take precedence. No input is silently decoded with replacement by the parser.

First adapter: NetStumbler 0.4.0 tab-separated text, including files without extensions. Both supplied variants must be recognized by content:

- `wi-scan summary with extensions`
- `wi-scan with extensions`

Keep the variant as provenance. Summary timestamps describe exported records, not necessarily the true scan start/end or a continuous route. Do not infer missing measurements from summary exports.

`.ns1` is binary and remains unsupported until the optional binary-adapter milestone. WiGLE and Kismet support are also deferred; a planned adapter must not report a successful empty import.

## Observed text layout

The supplied files have ASCII text, CRLF endings, four header lines, and 13 tab-separated fields per data line. These are fixture facts, not permission for a parser to assume headers always occupy those positions.

```text
# $Creator: Network Stumbler Version 0.4.0
# $Format: wi-scan with extensions
# Latitude<TAB>Longitude<TAB>...column names...
# $DateGMT: 2012-06-29
```

The real column header uses tabs, not literal `<TAB>` strings. The production parser must read recognized header keys, tolerate comments/blank lines, retain physical line numbers, and handle explicit date updates as specified in the implementation plan.

| Zero-based index | Field | Normalization contract for M1 |
|---:|---|---|
| 0 | Latitude | Hemisphere plus decimal degrees; N positive, S negative |
| 1 | Longitude | Hemisphere plus decimal degrees; E positive, W negative |
| 2 | `( SSID )` | Remove outer formatting only; preserve case/content and empty SSIDs |
| 3 | Type | Preserve source value, including `BSS` and `ad-hoc` |
| 4 | `( BSSID )` | Validate six octets and canonicalize to lowercase colon-delimited MAC |
| 5 | Time `(GMT)` | Combine with effective `$DateGMT` as UTC, not machine timezone |
| 6 | `[ SNR Sig Noise ]` | Preserve all three values and source units/status |
| 7 | `# ( Name )` | Preserve name; do not infer its meaning |
| 8 | Flags | Preserve raw string, including zero padding |
| 9 | Channelbits | Preserve raw string; any hex decoding is a separate derived value |
| 10 | BcnIntvl | Preserve reported value; no guessed unit conversion |
| 11 | DataRate | Preserve reported value; no guessed unit conversion |
| 12 | LastChannel | Parsed channel when valid; preserve original field |

Split on tabs with CSV quote processing disabled. Spaces, quotes, and parentheses within the SSID are data, not field delimiters. Preserve all original fields alongside normalized values. Reject an unsupported column layout with a diagnostic, rather than shifting columns silently.

### SSID wrapper/padding policy

This is an explicit implementation policy, not a claim that the original export can recover every ambiguous byte of an over-the-air SSID:

1. Identify the **outermost** opening/closing parentheses, not the first closing parenthesis encountered.
2. Remove the parentheses, then remove at most one ASCII padding space from each end of the interior, when present.
3. Preserve all remaining whitespace, case, punctuation, and Unicode content. Do not use unrestricted `.strip()` or Unicode normalization on the SSID.
4. Keep the original field string for auditability.

Examples (quotes below reveal whitespace and are not part of the field):

| Source field | Intended normalized SSID |
|---|---|
| `"( Alpha )"` | `"Alpha"` |
| `"(  )"` | `""` |
| `"( Lab (guest) )"` | `"Lab (guest)"` |
| `"( Lab  )"` | `"Lab "` |
| `"(  Lab )"` | `" Lab"` |
| `"( DDGuestWiFi  )"` from the GPS sample | `"DDGuestWiFi "` |

Name fields use their own outer `# ( ... )` wrapper. MAC parsing validates identity separately; do not reuse an SSID-trimming shortcut for all fields. Malformed wrappers need a diagnostic in M1.

### GPS, timestamps, and radio caveats

- The supplied no-GPS files use the pair `N 0.0000000`, `E 0.0000000`. For this adapter, normalize this pair to NULL/NULL with location status `missing`, never a map marker.
- A coordinate with only one zero component is not automatically missing. Do not apply this export-specific sentinel rule to all future adapters.
- Invalid/partial coordinates should retain the observation with NULL coordinates and a warning; latitude/longitude must be both present or both NULL.
- Map coordinates represent reported sightings, **not inferred physical AP locations**. No-GPS records must not borrow another session's coordinates.
- The source explicitly labels GMT. Do not replace missing dates/times with upload time or assume filename timestamps are authoritative.
- Explicit date headers take precedence over the documented near-midnight inference policy. Different effective dates must remain different observations even when all 13 raw fields match.
- `[ 0 -32618 -32618 ]` is treated as unavailable signal/noise for display while preserving its raw values. Positive sample signal values are not proven dBm.
- Empty SSID is an empty string, not an invented name or SQL NULL. Displaying “Empty/hidden SSID” does not prove the network was deliberately hidden.
- Default decoding will be strict UTF-8 with optional BOM; legacy encodings require an explicit override, not silent replacement.

## Identity and duplicate contract

- Global identity: canonical MAC.
- Session-network identity: `(session_id, mac_id, ssid)`.
- Observation identity: exact source fields plus resolved UTC timestamp, within a session-network. A versioned SHA-256 fingerprint supports this identity; compare serialized inputs on a digest match.
- Repeated identical observations collapse into one stored observation with an occurrence count. Changed time, signal, location, or any other source field remains a distinct observation.
- File hash controls exact re-upload idempotency; no observation deduplication across distinct sessions.

The baseline tests count full raw rows because all provided text fixtures have a single date and consistently formatted MAC/SSID fields. This is **not** a generic production fingerprint algorithm or a replacement for normalized-identity tests.

## Supplied sample baselines

Source files remain in `sample_data/`. They contain real identifiers and are currently untracked; do not copy them into the synthetic fixture directory or stage/publish them automatically. Tests using them require a local copy. Review permission/redaction before distributing them.

Counts exclude headers. “Observations” means expected retained observations after exact-record deduplication, not the legacy MAC/SSID filter's output.

| File | Rows | MACs | Session networks | Observations | Exact repeats | Located observations |
|---|---:|---:|---:|---:|---:|---:|
| `session1` | 44 | 44 | 44 | 44 | 0 | 44 |
| `session7-nogps.txt` | 1,362 | 197 | 197 | 1,313 | 49 | 0 |
| `session7-nogps-subsample.txt` | 200 | 48 | 48 | 180 | 20 | 0 |

All three dates are `2012-06-29` GMT:

| File | Earliest reported time | Latest reported time | Reported span |
|---|---|---|---:|
| `session1` | 17:10:41 | 17:12:00 | 79 seconds |
| `session7-nogps.txt` | 21:51:53 | 22:00:31 | 518 seconds |
| `session7-nogps-subsample.txt` | 21:51:53 | 21:55:30 | 217 seconds |

The full no-GPS file has 1,249 distinct MAC/SSID/clock-time keys but 1,313 distinct full rows. Thus even adding clock time to a MAC/SSID deduplication key discards different same-second measurements. The legacy test's count of 1,165 is **repeated MAC/SSID appearances**, not exact duplicate observations.

Additional fixed facts asserted in `tests/test_fixture_baselines.py`:

- Empty-SSID rows: 4 / 159 / 25 for the GPS/full-no-GPS/subsample files.
- Unavailable-signal rows: 0 / 326 / 57 respectively.
- Full no-GPS network types: 1,251 `BSS` rows and 111 `ad-hoc` rows.
- All three text sources retain their original CRLF endings and 13-column layout.

Binary sample `20120629134817-session1.ns1` was identified by the local `file` utility as a NetStumbler log with 469 stations. There is no verified decoder or full text-equivalence fixture yet; do not assert that the 44-row text sample represents all its content.

## Synthetic fixtures

`tests/fixtures/netstumbler/` contains fabricated captures, using locally administered MACs `02:00:00:00:00:xx` and arbitrary coordinates. They were not copied from real scans. Each file represents a separate session; only the explicitly identical pair within `observation-history.txt` should collapse.

| Fixture | Rows | MACs | Session networks | Observations | Exact repeats | Located observations |
|---|---:|---:|---:|---:|---:|---:|
| `observation-history.txt` | 5 | 1 | 1 | 4 | 1 | 4 |
| `ssid-identities.txt` | 4 | 3 | 4 | 4 | 0 | 4 |
| `later-session.txt` | 1 | 1 | 1 | 1 | 0 | 1 |
| `no-gps.txt` | 2 | 1 | 1 | 2 | 0 | 0 |
| `mixed-gps.txt` | 3 | 1 | 1 | 3 | 0 | 2 |
| `ssid-content.txt` | 4 | 1 | 4 | 4 | 0 | 4 |

Coverage:

- `observation-history.txt`: two identical rows, then only time changes, then only signal changes, then only latitude changes. All belong to the same session-network.
- `ssid-identities.txt`: one MAC changes SSID; a second MAC shares that new SSID; a third has an empty SSID.
- `later-session.txt`: the first MAC appears on the next date with a third SSID, using the summary variant. When imported together with `ssid-identities.txt`, expect two sessions, three global MACs, five session-networks, and five observations.
- `no-gps.txt`: two retained observations for one network, including an unavailable-signal row. Both stay off the map.
- `mixed-gps.txt`: one network has a missing-fix row and two located rows, including southern/western hemispheres. Expected signed locations are `(10, 20)` and `(-10, -20)`; missing GPS is never filled from either.
- `ssid-content.txt`: nested parentheses, leading/trailing content spaces, and empty SSID. Exact intended normalized names are documented above.

M0 tests verify the source facts and that the synthetic cases have not accidentally changed. M1 must test actual parser output for these cases. Add malformed files, date rollover/updates, BOM/legacy encoding, invalid coordinates, and resource-limit fixtures during M1 rather than pretend the baseline tests validate those behaviors.

## Reproducing the baseline

From the repository root, with development requirements installed:

```sh
# Raw sample and synthetic fixture inventory (no application parser/ORM imports):
python -m pytest -q tests/test_fixture_baselines.py

# Synthetic-only inventory when private sample_data is unavailable:
python -m pytest -q tests/test_fixture_baselines.py -k 'not supplied_sample'

# Entire suite, including the original 12 tests (requires sample_data):
python -m pytest -q
```

Expected values are reviewed literals in the tests, not generated by `main.py` or any future parser. When implementing M1/M3, assert these same counts against the parser/importer's public interface. Do not substitute this fixture-inspection helper for exercising application behavior.
