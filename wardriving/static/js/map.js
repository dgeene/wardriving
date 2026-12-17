/* Pinned local Leaflet/MarkerCluster; source-derived popup text never becomes HTML. */
(() => {
  "use strict";
  const config = JSON.parse(document.getElementById("map-config").textContent);
  const status = document.getElementById("map-status");
  const form = document.getElementById("map-filters");
  const sessionSelect = document.getElementById("map-session");
  const projectionNotice = document.getElementById("projection-warning");
  const projectionText = projectionNotice.textContent;
  const MERCATOR = 85.0511287798066;
  if (!window.L || !L.markerClusterGroup) {
    status.textContent = "Map libraries could not load. Session lists remain available.";
    status.dataset.state = "error";
    return;
  }
  const map = L.map("sighting-map", {worldCopyJump: true, minZoom: 0, maxZoom: 19,
    zoomAnimation: false, fadeAnimation: false}).fitWorld();
  const clusters = L.markerClusterGroup({animate: false, showCoverageOnHover: false,
    spiderfyOnMaxZoom: true, removeOutsideVisibleBounds: true});
  map.addLayer(clusters);
  const attribution = document.getElementById("tile-attribution").cloneNode(true);
  attribution.removeAttribute("id");
  // outerHTML is serialization of our escaped DOM node, not imported source text.
  map.attributionControl.addAttribution(attribution.outerHTML);
  if (config.tileUrl) {
    const tileStatus = document.getElementById("tile-status");
    let tileErrors = 0;
    const tiles = L.tileLayer(config.tileUrl, {maxZoom: 19, keepBuffer: 0,
      updateWhenIdle: true, updateWhenZooming: false});
    tiles.on("loading", () => { tileErrors = 0; tileStatus.textContent = "Loading basemap tiles…"; });
    tiles.on("tileerror", () => {
      tileErrors += 1;
      tileStatus.textContent = "Basemap unavailable or incomplete. Sightings still work; check the provider/network.";
    });
    tiles.on("load", () => {
      tileStatus.textContent = tileErrors ? "Basemap unavailable or incomplete. Sightings still work; check the provider/network." : "";
    });
    tiles.addTo(map);
  }

  let activeFilters = config.initialFilters;
  let metadata = config.initialSession;
  let preparing = true;
  let canQuery = false;
  let mapVersion = 0;
  let selectionVersion = 0;
  let controller = null;
  let selectionController = null;
  let timer = null;

  function message(text, state) {
    status.textContent = text;
    status.dataset.state = state;
  }
  function cancelMap() {
    mapVersion += 1;
    clearTimeout(timer);
    if (controller) controller.abort();
  }
  function filtersFromForm() {
    return Object.fromEntries(Array.from(new FormData(form)).filter(([, value]) => value !== ""));
  }
  function viewport() {
    const bounds = map.getBounds();
    const width = bounds.getEast() - bounds.getWest();
    const wrap = value => ((value + 180) % 360 + 360) % 360 - 180;
    const west = width >= 360 ? -180 : wrap(bounds.getWest());
    const east = width >= 360 ? 180 : wrap(bounds.getEast());
    return [west, Math.max(-90, bounds.getSouth()), east, Math.min(90, bounds.getNorth())].join(",");
  }
  function line(parent, label, value) {
    const p = document.createElement("p");
    p.textContent = `${label}: ${value}`;
    parent.appendChild(p);
  }
  function popup(feature) {
    const p = feature.properties;
    const box = document.createElement("article");
    const heading = document.createElement("h3");
    heading.className = "ssid";
    heading.textContent = p.ssid || "Empty/hidden SSID";
    box.appendChild(heading);
    line(box, "Observed here", `${feature.geometry.coordinates[1]}, ${feature.geometry.coordinates[0]}`);
    line(box, "Reported time", p.observed_at ? p.observed_at.replace("T", " ").replace("Z", " UTC") : "Unknown");
    line(box, "MAC", p.mac);
    line(box, "Matching retained observations when loaded", p.matching_observation_count);
    line(box, "Exact occurrences of this representative record", p.occurrence_count);
    line(box, "Channel", p.channel === null ? "Unknown" : p.channel);
    line(box, "Signal", p.signal_status === "reported" ?
      `${p.signal_raw} (${p.signal_unit}; raw SNR ${p.snr_raw}, noise ${p.noise_raw})` :
      `${p.signal_status}; no normal strength measurement (${p.signal_unit})`);
    for (const [href, text] of [[`/sessions/${p.session_id}`, `Session: ${p.session_name}`],
      [`/networks/${p.network_id}`, "Observation list"], [`/macs/${p.mac_id}`, "MAC history"]]) {
      const link = document.createElement("a");
      link.href = href;
      link.textContent = text;
      const paragraph = document.createElement("p");
      paragraph.appendChild(link);
      box.appendChild(paragraph);
    }
    return box;
  }
  async function load(version) {
    controller = new AbortController();
    const params = new URLSearchParams(activeFilters);
    params.set("bbox", viewport());
    params.set("limit", config.maxFeatures);
    try {
      const response = await fetch(`/api/map?${params}`, {signal: controller.signal});
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const result = await response.json();
      if (version !== mapVersion) return;
      clusters.clearLayers();
      let unavailable = 0;
      const points = [];
      for (const feature of result.features) {
        const [longitude, latitude] = feature.geometry.coordinates;
        if (Math.abs(latitude) > MERCATOR) { unavailable += 1; continue; }
        // Draw in the nearest world copy, without modifying stored/canonical coordinates.
        const displayLongitude = longitude + 360 * Math.round((map.getCenter().lng - longitude) / 360);
        const marker = L.circleMarker([latitude, displayLongitude], {radius: 7,
          color: "#07589c", fillColor: "#1584d4", fillOpacity: 0.85, weight: 2,
          className: "sighting-dot", bubblingMouseEvents: false});
        // Keep a selected sighting readable if auto-pan triggers a viewport reload.
        // Binding the popup to a clustered layer would close it on clearLayers().
        marker.on('click', () => L.popup({maxHeight: 240})
          .setLatLng(marker.getLatLng()).setContent(popup(feature)).openOn(map));
        points.push(marker);
      }
      clusters.addLayers(points);
      let text = result.matched_count ?
        `Showing ${result.returned_count} of ${result.matched_count} matching ${result.mode === "networks" ? "session-networks" : "observations"}.` :
        "No located observations match this viewport and these filters. Try another view/filter or browse session lists.";
      if (unavailable) text += ` ${unavailable} returned points cannot be drawn in Web Mercator; use their list views.`;
      if (result.truncated) text += " Results are truncated: zoom in or filter to see more. This map is incomplete.";
      message(text, result.truncated ? "truncated" : (result.matched_count ? "ready" : "empty"));
    } catch (error) {
      if (error.name === "AbortError" || version !== mapVersion) return;
      clusters.clearLayers();
      message(`Unable to load sightings (${error.message}). Check filters/network, then retry.`, "error");
    }
  }
  function schedule() {
    if (preparing || !canQuery) return;
    cancelMap();
    const version = mapVersion;
    message("Loading sightings…", "loading");
    timer = setTimeout(() => load(version), 200);
  }
  function fit() {
    if (!metadata) { map.fitWorld({animate: false}); return; }
    if (!metadata.bounds) return; // no fabricated coordinates or empty fitBounds
    const b = metadata.bounds;
    const clamp = value => Math.max(-MERCATOR, Math.min(MERCATOR, value));
    map.fitBounds([[clamp(b.south), b.west], [clamp(b.north), b.east]],
      {animate: false, padding: [24, 24], maxZoom: 16});
  }
  async function applyFilters(forceFit = false, initial = false) {
    const next = filtersFromForm();
    const changedSession = String(next.session_id || "") !== String(activeFilters.session_id || "");
    activeFilters = next;
    const version = ++selectionVersion;
    cancelMap();
    if (selectionController) selectionController.abort();
    selectionController = new AbortController();
    preparing = true;
    canQuery = false;
    clusters.clearLayers();
    map.closePopup();
    message("Loading session information…", "loading");
    try {
      let selectedMetadata = null;
      if (next.session_id) {
        if (initial && metadata && String(metadata.id) === next.session_id) selectedMetadata = metadata;
        else {
          const response = await fetch(`/api/sessions/${encodeURIComponent(next.session_id)}`,
            {signal: selectionController.signal});
          if (!response.ok) throw new Error(`HTTP ${response.status}`);
          selectedMetadata = await response.json();
        }
      }
      if (version !== selectionVersion) return;
      metadata = selectedMetadata;
      projectionNotice.textContent = projectionText;
      if (metadata && metadata.bounds && (metadata.bounds.south < -MERCATOR || metadata.bounds.north > MERCATOR)) {
        projectionNotice.textContent += " The selected session contains such locations; they are not moved to a false map position.";
      }
      history.replaceState(null, "", `/map${new URLSearchParams(next).size ? `?${new URLSearchParams(next)}` : ""}`);
      if (metadata && !["ready", "ready_with_warnings"].includes(metadata.status)) {
        message("This session is not a completed import. See its diagnostics in the session list.", "empty");
        return;
      }
      if (metadata && !metadata.counts.located_observation_count) {
        message("No GPS locations in this session. Browse its network and observation lists; no map positions are invented.", "empty");
        return;
      }
      if (forceFit || changedSession || initial) fit();
      canQuery = true;
    } catch (error) {
      if (error.name !== "AbortError" && version === selectionVersion) {
        message(`Unable to load session information (${error.message}). Retry or use session lists.`, "error");
      }
    } finally {
      if (version === selectionVersion) {
        preparing = false;
        if (canQuery) schedule();
      }
    }
  }

  // The selector is paginated independently; never fetch the entire session inventory.
  let pickerPage = config.sessionPage;
  let pickerVersion = 0;
  let pickerController = null;
  const pickerStatus = document.getElementById("session-page-status");
  function drawSessions(result) {
    const selectedId = String(sessionSelect.value || activeFilters.session_id || "");
    sessionSelect.replaceChildren(new Option("All completed sessions", ""));
    for (const item of result.items) sessionSelect.add(new Option(item.display_name, String(item.id)));
    if (selectedId && !result.items.some(item => String(item.id) === selectedId)) {
      sessionSelect.add(new Option(metadata && String(metadata.id) === selectedId ? metadata.display_name : `Selected session ${selectedId}`, selectedId));
    }
    sessionSelect.value = selectedId;
    pickerStatus.textContent = `Session page ${result.page}; ${result.total} matches.`;
    document.getElementById("sessions-prev").disabled = result.page <= 1;
    document.getElementById("sessions-next").disabled = result.page * result.limit >= result.total;
  }
  async function findSessions(page) {
    const version = ++pickerVersion;
    if (pickerController) pickerController.abort();
    pickerController = new AbortController();
    const params = new URLSearchParams({page, limit: 50, q: document.getElementById("session-search").value});
    pickerStatus.textContent = "Loading session choices…";
    try {
      const response = await fetch(`/api/sessions?${params}`, {signal: pickerController.signal});
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const result = await response.json();
      if (version !== pickerVersion) return;
      pickerPage = result;
      drawSessions(result);
    } catch (error) {
      if (error.name !== "AbortError" && version === pickerVersion) pickerStatus.textContent = "Unable to load session choices. Retry Find.";
    }
  }
  drawSessions(pickerPage);
  form.addEventListener("submit", event => { event.preventDefault(); applyFilters(); });
  sessionSelect.addEventListener("change", () => applyFilters(true));
  document.getElementById("fit-session").addEventListener("click", () => applyFilters(true));
  document.getElementById("session-search-button").addEventListener("click", () => findSessions(1));
  document.getElementById("session-search").addEventListener("keydown", event => {
    if (event.key === "Enter") { event.preventDefault(); findSessions(1); }
  });
  document.getElementById("sessions-prev").addEventListener("click", () => findSessions(pickerPage.page - 1));
  document.getElementById("sessions-next").addEventListener("click", () => findSessions(pickerPage.page + 1));
  map.on("moveend", schedule);
  applyFilters(true, true);
})();
