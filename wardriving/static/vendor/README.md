# Vendored map assets

Runtime assets are local and version-pinned; the browser does not contact a JS/CSS CDN.

| Directory | Upstream version | License |
|---|---|---|
| `leaflet/` | Leaflet 1.9.4 | BSD 2-Clause; full notice in `leaflet/LICENSE` |
| `markercluster/` | Leaflet.markercluster 1.5.3 | MIT; full notice in `markercluster/LICENSE` |

`manifest.json` records the exact versioned HTTPS source URL and SHA-256 of each
JS/CSS/image/license file. Sources were downloaded from the versioned npm package
distributions served by unpkg.com. `tests/test_map.py` verifies every recorded
checksum without downloading anything.

Do not silently replace these with latest/CDN links. Review licenses, compatibility,
security changes and browser tests before updating a version or its manifest.
Developer source maps are not bundled; they are not needed for runtime. There is
no Node/npm build step. Vendor assets are distinct from basemap tiles: tiles still
come from the configured provider unless `WARD_TILE_URL` is empty.
