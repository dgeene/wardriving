"""Opt-in Chromium smoke tests. All tile traffic is intercepted, never sent to OSM."""
from io import BytesIO
import base64
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request

import pytest

from wardriving.cli import upgrade_database
from wardriving.db import create_db_engine, sqlite_url
from wardriving.services.imports import ImportService

pytestmark = pytest.mark.skipif(os.environ.get('WARD_RUN_BROWSER_TESTS') != '1',
                               reason='Opt in with WARD_RUN_BROWSER_TESTS=1; see requirements-browser.txt')
ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / 'tests/fixtures/netstumbler'
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIHWP4z8DwHwAFgAI/ScLbtAAAAABJRU5ErkJggg==')


@pytest.fixture(scope='module')
def server(tmp_path_factory):
    directory = tmp_path_factory.mktemp('browser-archive')
    database = directory / 'browser.db'
    upgrade_database(database)
    engine = create_db_engine(sqlite_url(database))
    try:
        service = ImportService(engine, directory / 'sources')
        gps = service.import_path(ROOT / 'sample_data/session1').session_id
        no_gps = service.import_path(FIX / 'no-gps.txt').session_id
        coincident = service.import_path(FIX / 'ssid-identities.txt').session_id
        lines = (FIX / 'observation-history.txt').read_bytes().splitlines()
        malicious = b'<img src=x onerror="window.pwned=1"> (guest)'
        data = b'\n'.join(lines[:4]) + b'\n' + lines[4].replace(b'Alpha', malicious)
        xss = service.import_stream(BytesIO(data), 'safe-popup.txt').session_id
        polar_data = b'\n'.join(lines[:4]) + b'\n' + lines[4].replace(b'N 10.0000000', b'N 90.0000000')
        polar = service.import_stream(BytesIO(polar_data), 'polar.txt').session_id
    finally:
        engine.dispose()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    url = f'http://127.0.0.1:{port}'
    env = dict(os.environ, WARD_DATABASE=str(database), WARD_STORAGE=str(directory / 'sources'),
               WARD_TILE_URL='https://tiles.example.invalid/{z}/{x}/{y}.png',
               WARD_TILE_ATTRIBUTION='Test tiles · © OpenStreetMap contributors')
    process = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'main:app', '--host', '127.0.0.1',
        '--port', str(port), '--workers', '1', '--no-access-log'], cwd=ROOT, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        for _ in range(100):
            if process.poll() is not None:
                pytest.fail(process.communicate()[1])
            try:
                urllib.request.urlopen(url + '/health', timeout=1).close()
                break
            except OSError:
                time.sleep(.1)
        else:
            pytest.fail('Browser-test server failed to start')
        yield dict(url=url, gps=gps, no_gps=no_gps, coincident=coincident, xss=xss, polar=polar)
    finally:
        process.terminate()
        try:
            process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()


@pytest.fixture
def page(server):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={'width': 1200, 'height': 1000})
        def intercept(route):
            if route.request.url.startswith(server['url'] + '/'):
                route.continue_()
            elif route.request.url.startswith('https://tiles.example.invalid/'):
                route.fulfill(status=200, content_type='image/png', body=PNG)
            else:
                route.abort()  # browser suite is never allowed to contact external services
        context.route('**/*', intercept)
        page = context.new_page()
        yield page
        context.close()
        browser.close()


def wait_state(page, state):
    page.wait_for_function('(state) => document.querySelector("#map-status").dataset.state === state', arg=state)


def test_map_loads_under_csp_and_no_gps_selection_does_not_borrow_locations(page, server):
    from playwright.sync_api import expect
    errors, csp_errors, tile_referers = [], [], []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.on('console', lambda msg: csp_errors.append(msg.text)
            if 'Content Security Policy' in msg.text else None)
    page.on('request', lambda request: tile_referers.append(request.headers.get('referer'))
            if request.url.startswith('https://tiles.example.invalid/') else None)
    page.goto(f"{server['url']}/map?session_id={server['gps']}")
    wait_state(page, 'ready')
    expect(page.locator('#map-status')).to_contain_text('44 of 44')
    expect(page.locator('.leaflet-control-attribution')).to_contain_text('© OpenStreetMap contributors')
    assert not errors and not csp_errors
    assert tile_referers and all(value == server['url'] + '/' for value in tile_referers)
    page.select_option('#map-session', str(server['no_gps']))
    wait_state(page, 'empty')
    expect(page.locator('#map-status')).to_contain_text('No GPS locations in this session')
    assert page.locator('path.sighting-dot').count() == 0
    assert page.locator('.marker-cluster').count() == 0


def test_safe_popup_uses_text_and_links_even_for_html_ssid(page, server):
    from playwright.sync_api import expect
    page.goto(f"{server['url']}/map?session_id={server['xss']}")
    wait_state(page, 'ready')
    page.locator('path.sighting-dot').click()
    popup = page.locator('.leaflet-popup-content')
    expect(popup).to_contain_text('<img src=x onerror="window.pwned=1"> (guest)')
    assert popup.locator('img, script').count() == 0
    assert page.evaluate('window.pwned') is None
    expect(popup).to_contain_text('Observed here')
    expect(popup).to_contain_text('netstumbler_raw')
    expect(popup.get_by_role('link', name='Observation list')).to_have_attribute('href', '/networks/' + str(
        page.request.get(server['url'] + f"/api/sessions/{server['xss']}/networks").json()['items'][0]['id']))


def test_coincident_ssids_and_macs_remain_discoverable_in_cluster(page, server):
    page.goto(f"{server['url']}/map?session_id={server['coincident']}")
    wait_state(page, 'ready')
    for _ in range(3):
        page.locator('.leaflet-control-zoom-in').click()
    wait_state(page, 'ready')
    page.locator('.marker-cluster').click()
    page.wait_for_function('() => document.querySelectorAll("path.sighting-dot").length === 4')
    seen = set()
    for point in page.locator('path.sighting-dot').all():
        point.click(force=True)
        seen.add(page.locator('.leaflet-popup-content').inner_text())
        page.locator('.leaflet-popup-close-button').click()
    assert len(seen) == 4


def test_error_and_truncation_states_are_explicit_and_recoverable(page, server):
    from playwright.sync_api import expect
    page.route('**/api/map?**', lambda route: route.fulfill(status=503, content_type='application/json', body='{}'))
    page.goto(f"{server['url']}/map?session_id={server['gps']}")
    wait_state(page, 'error')
    assert page.locator('path.sighting-dot').count() == 0
    page.unroute('**/api/map?**')
    def cap(route):
        from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
        parts = urlsplit(route.request.url)
        query = parse_qs(parts.query)
        query['limit'] = ['2']
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query, doseq=True), ''))
        response = route.fetch(url=url)
        route.fulfill(response=response)
    page.route('**/api/map?**', cap)
    page.get_by_role('button', name='Apply filters').click()
    wait_state(page, 'truncated')
    expect(page.locator('#map-status')).to_contain_text('2 of 44')
    expect(page.locator('#map-status')).to_contain_text('zoom in or filter')


def test_late_response_cannot_replace_new_filter_results(page, server):
    from playwright.sync_api import expect
    page.add_init_script('''
      const originalFetch = window.fetch;
      let firstMap = true;
      window.fetch = async (url, options = {}) => {
        if (String(url).startsWith('/api/map?') && firstMap) {
          firstMap = false;
          const response = await originalFetch(url, {...options, signal: undefined});
          return await new Promise(resolve => {window.releaseOldMap = () => resolve(response);});
        }
        return originalFetch(url, options);
      };
    ''')
    page.goto(f"{server['url']}/map?session_id={server['gps']}")
    page.wait_for_function('() => typeof window.releaseOldMap === "function"')
    page.locator('input[name=q]').fill('no-such-ssid-12345')
    page.get_by_role('button', name='Apply filters').click()
    wait_state(page, 'empty')
    page.evaluate('window.releaseOldMap()')
    page.wait_for_timeout(300)
    expect(page.locator('#map-status')).to_contain_text('No located observations match')
    assert page.locator('path.sighting-dot').count() == 0


def test_polar_source_points_are_not_moved_to_fake_marker_positions(page, server):
    from playwright.sync_api import expect
    page.goto(f"{server['url']}/map?session_id={server['polar']}")
    wait_state(page, 'empty')
    expect(page.locator('#projection-warning')).to_contain_text('selected session contains such locations')
    assert page.locator('path.sighting-dot').count() == 0
    data = page.request.get(server['url'] + f"/api/map?bbox=-180,-90,180,90&session_id={server['polar']}").json()
    assert data['features'][0]['geometry']['coordinates'] == [20, 90]


def test_tile_failure_does_not_hide_sighting_results(page, server):
    from playwright.sync_api import expect
    page.route('https://tiles.example.invalid/**', lambda route: route.abort())
    page.goto(f"{server['url']}/map?session_id={server['gps']}")
    wait_state(page, 'ready')
    expect(page.locator('#tile-status')).to_contain_text('Basemap unavailable')
    expect(page.locator('#map-status')).to_contain_text('44 of 44')
