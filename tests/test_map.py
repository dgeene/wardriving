"""Map query/HTTP contracts. No external tile requests or browser required."""
from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from wardriving.app import create_app
from wardriving.cli import upgrade_database
from wardriving.config import Settings, STATIC
from wardriving.models import Observation, ScanSession

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / 'tests/fixtures/netstumbler'
SOURCE = (FIX / 'observation-history.txt').read_bytes()
HEADER = b'\n'.join(SOURCE.splitlines()[:4]) + b'\n'
ROW = SOURCE.splitlines()[4]
WORLD = '-180,-90,180,90'


@contextmanager
def map_client(tmp_path, **settings):
    path = tmp_path / 'map.db'
    upgrade_database(path)
    with TestClient(create_app(Settings(database_path=path, tile_url='', **settings)),
                    base_url='http://127.0.0.1') as client:
        yield client


@pytest.fixture
def client(tmp_path):
    with map_client(tmp_path) as client:
        yield client


def ingest(client, data=SOURCE):
    return client.app.state.imports.import_stream(BytesIO(data), 'synthetic.txt')


def map_data(client, **filters):
    response = client.get('/api/map', params=dict(bbox=WORLD, **filters))
    assert response.status_code == 200, response.text
    return response.json()


def positions(points):
    rows = []
    for latitude, longitude in points:
        fields = ROW.split(b'\t')
        fields[0] = f"{'N' if latitude >= 0 else 'S'} {abs(latitude):.7f}".encode()
        fields[1] = f"{'E' if longitude >= 0 else 'W'} {abs(longitude):.7f}".encode()
        rows.append(b'\t'.join(fields))
    return HEADER + b'\n'.join(rows)


@pytest.mark.parametrize('mode', ['networks', 'observations'])
def test_supplied_gps_and_no_gps_maps(client, mode):
    gps = client.app.state.imports.import_path(ROOT / 'sample_data/session1')
    no_gps = client.app.state.imports.import_path(ROOT / 'sample_data/session7-nogps.txt')
    result = map_data(client, mode=mode)
    assert result['type'] == 'FeatureCollection'
    assert result['matched_count'] == result['returned_count'] == len(result['features']) == 44
    assert result['truncated'] is False
    assert {f['properties']['session_id'] for f in result['features']} == {gps.session_id}
    assert all(f['geometry']['type'] == 'Point' and f['geometry']['coordinates'][0] < 0
               and f['geometry']['coordinates'][1] > 0 for f in result['features'])
    assert all(f['properties']['observed_at'].endswith('Z') for f in result['features'])
    assert map_data(client, session_id=no_gps.session_id, mode=mode)['features'] == []


def test_representative_is_chosen_after_viewport_and_time_filters(client):
    ingest(client)
    result = map_data(client)
    assert result['matched_count'] == 1
    feature = result['features'][0]
    assert feature['properties']['matching_observation_count'] == 4
    assert feature['properties']['occurrence_count'] == 2
    assert feature['properties']['observed_at'] == '2020-01-02T10:00:00Z'
    later = map_data(client, start='2020-01-02T10:00:01Z')
    assert later['features'][0]['properties']['matching_observation_count'] == 3
    # Two same-time records at the same coordinate differ in signal: lower ID wins.
    assert later['features'][0]['properties']['signal_raw'] == 64
    clipped = client.get('/api/map', params={'bbox': '20,10.00005,20,10.0002'}).json()
    assert clipped['features'][0]['geometry']['coordinates'] == [20, 10.0001]
    assert clipped['features'][0]['properties']['matching_observation_count'] == 1
    earlier = map_data(client, end='2020-01-02T10:00:01Z')
    assert earlier['features'][0]['properties']['matching_observation_count'] == 1
    observations = map_data(client, mode='observations')
    assert observations['matched_count'] == 4  # not source rows / occurrence total of 5
    assert all(f['properties']['matching_observation_count'] == 1 for f in observations['features'])


def test_null_times_sort_last_and_never_gain_an_upload_timestamp(client):
    ingest(client)
    with Session(client.app.state.engine) as db, db.begin():
        first = db.scalar(select(Observation).order_by(Observation.id))
        first.observed_at = None
    feature = map_data(client)['features'][0]
    assert feature['properties']['observed_at'] == '2020-01-02T10:00:01Z'
    with Session(client.app.state.engine) as db, db.begin():
        for row in db.scalars(select(Observation)):
            row.observed_at = None
    assert map_data(client)['features'][0]['properties']['observed_at'] is None
    assert map_data(client, start='2020-01-02T00:00:00Z')['matched_count'] == 0


def test_identity_filter_counts_shared_ssids_and_cross_session_macs(client):
    ingest(client, (FIX / 'ssid-identities.txt').read_bytes())
    ingest(client, (FIX / 'later-session.txt').read_bytes())
    result = map_data(client)
    assert result['matched_count'] == 5
    assert len({f['id'] for f in result['features']}) == 5
    renamed = map_data(client, q='Renamed')
    assert renamed['matched_count'] == 2
    assert len({f['properties']['mac_id'] for f in renamed['features']}) == 2
    assert map_data(client, q='02:00:00:00:00:01')['matched_count'] == 3
    mac_id = next(f['properties']['mac_id'] for f in result['features'] if f['properties']['ssid'] == 'Alpha')
    assert map_data(client, mac_id=mac_id)['matched_count'] == 3
    assert any(f['properties']['ssid'] == '' for f in result['features'])
    for value in ('%', '_', "%' OR 1=1 --"):
        assert map_data(client, q=value)['matched_count'] == 0


@pytest.mark.parametrize('bbox,count', [
    ('170,-20,-170,20', 4), ('-170,-20,170,20', 1),
    ('170,10,180,10', 3), ('-180,10,-170,10', 3),
    ('180,10,180,10', 2), ('-180,10,-180,10', 2),
    ('180,10,-180,10', 2), ('179,10,179,10', 1),
])
def test_antimeridian_and_inclusive_boundaries(client, bbox, count):
    ingest(client, positions([(10, 179), (10, -179), (10, 0), (10, 180), (10, -180)]))
    result = client.get('/api/map', params=dict(bbox=bbox, mode='observations')).json()
    assert result['matched_count'] == result['returned_count'] == count


def test_caps_are_explicit_deterministic_and_count_groups_not_records(client):
    ingest(client, (FIX / 'ssid-identities.txt').read_bytes())
    full = map_data(client)
    first = map_data(client, limit=2)
    second = map_data(client, limit=2)
    assert first == second
    assert first['matched_count'] == 4
    assert first['returned_count'] == len(first['features']) == 2
    assert first['truncated'] is True
    assert first['features'] == full['features'][:2]
    assert [f['properties']['network_id'] for f in full['features']] == sorted(f['properties']['network_id'] for f in full['features'])


def test_server_can_lower_but_not_raise_hard_cap(tmp_path):
    with map_client(tmp_path, max_map_features=2) as client:
        ingest(client, (FIX / 'ssid-identities.txt').read_bytes())
        result = map_data(client, limit=5000)
        assert result['limit'] == result['returned_count'] == 2
        assert result['matched_count'] == 4 and result['truncated']
    with pytest.raises(ValueError):
        Settings(max_map_features=5001)


@pytest.mark.parametrize('query', [
    {}, {'bbox': '1,2,3'}, {'bbox': 'NaN,-90,180,90'}, {'bbox': '-180,-90,inf,90'},
    {'bbox': '-181,-90,180,90'}, {'bbox': '-180,-91,180,90'}, {'bbox': '-180,10,180,-10'},
    {'bbox': WORLD, 'limit': 5001}, {'bbox': WORLD, 'limit': 0}, {'bbox': WORLD, 'mode': 'routers'},
    {'bbox': WORLD, 'session_id': 0}, {'bbox': WORLD, 'mac_id': -1},
    {'bbox': WORLD, 'start': '2020-01-01'},
    {'bbox': WORLD, 'start': '2021-01-01T00:00:00Z', 'end': '2020-01-01T00:00:00Z'},
])
def test_invalid_map_queries_are_422(client, query):
    assert client.get('/api/map', params=query).status_code == 422


def test_missing_resources_and_nonready_data_are_not_exposed(client):
    assert client.get('/api/map', params=dict(bbox=WORLD, session_id=999)).status_code == 404
    assert client.get('/api/map', params=dict(bbox=WORLD, mac_id=999)).status_code == 404
    result = ingest(client)
    with Session(client.app.state.engine) as db, db.begin():
        db.get(ScanSession, result.session_id).status = 'processing'
    assert map_data(client)['matched_count'] == 0
    assert map_data(client, session_id=result.session_id)['features'] == []


def test_mixed_gps_zero_component_and_polar_coordinates_stay_truthful(client):
    mixed = ingest(client, (FIX / 'mixed-gps.txt').read_bytes())
    assert map_data(client, session_id=mixed.session_id)['matched_count'] == 1
    assert map_data(client, mode='observations', session_id=mixed.session_id)['matched_count'] == 2
    polar = ingest(client, positions([(90, 20), (0, 20)]))
    result = map_data(client, mode='observations', session_id=polar.session_id)
    assert {tuple(f['geometry']['coordinates']) for f in result['features']} == {(20, 90), (20, 0)}
    assert 'projection' in client.get(f'/map?session_id={polar.session_id}').text


def test_map_html_csp_config_links_and_no_gps_fallback(client):
    result = ingest(client, (FIX / 'no-gps.txt').read_bytes())
    page = client.get(f'/map?session_id={result.session_id}')
    assert page.status_code == 200
    assert 'Basemap tiles are disabled' in page.text
    assert '© OpenStreetMap contributors' in page.text
    assert '/static/vendor/leaflet/leaflet.js' in page.text
    assert '/static/vendor/markercluster/leaflet.markercluster.js' in page.text
    assert page.headers['referrer-policy'] == 'strict-origin-when-cross-origin'
    assert 'tile.openstreetmap.org' not in page.headers['content-security-policy']
    assert "script-src 'self'" in page.headers['content-security-policy']
    assert client.get('/map?session_id=999').status_code == 404


def test_default_and_custom_tile_configuration_has_precise_csp(tmp_path):
    path = tmp_path / 'tiles.db'
    upgrade_database(path)
    settings = Settings(database_path=path)
    with TestClient(create_app(settings), base_url='http://127.0.0.1') as client:
        csp = client.get('/map').headers['content-security-policy']
        assert "img-src 'self' data: https://tile.openstreetmap.org;" in csp
        assert 'tile.openstreetmap.org' not in client.get('/sessions').headers['content-security-policy']
    custom = Settings(database_path=path, tile_url='https://tiles.example.org/r/{z}/{x}/{y}.png',
                      tile_attribution='Example provider & OSM', tile_attribution_url='https://example.org/terms')
    with TestClient(create_app(custom), base_url='http://127.0.0.1') as client:
        page = client.get('/map')
        assert 'https://tiles.example.org;' in page.headers['content-security-policy']
        assert 'tile.openstreetmap.org' not in page.headers['content-security-policy']
        assert 'Example provider &amp; OSM' in page.text


@pytest.mark.parametrize('url', ['javascript:alert(1)', 'http://tiles.example.org/{z}/{x}/{y}',
    'https://user:password@tiles.example.org/{z}/{x}/{y}',
    'https://{s}.example.org/{z}/{x}/{y}', 'https://tiles.example.org/{z}/{x}',
    'https://tiles.example.org/{z}/{x}/{y}?q={ssid}',
    'https://tiles.example.org/{z}/{x}/{y}\n;script-src unsafe-inline'])
def test_invalid_tile_urls_are_rejected(url):
    with pytest.raises(ValueError):
        Settings(tile_url=url)


def test_map_json_config_and_api_preserve_untrusted_names_without_script_injection(client):
    malicious = b'</script><script>window.pwned=1</script>'
    ingest(client, HEADER + ROW.replace(b'Alpha', malicious))
    result = map_data(client)
    assert result['features'][0]['properties']['ssid'] == malicious.decode()
    # Session filenames enter the selector/config too, not just the HTML table.
    with Session(client.app.state.engine) as db, db.begin():
        db.get(ScanSession, 1).display_name = malicious.decode()
    html = client.get('/map?session_id=1').text
    assert '</script><script>window.pwned=1</script>' not in html
    assert '\\u003c/script\\u003e' in html


def test_map_queries_are_bounded_and_vendor_checksums_match(client):
    ingest(client)
    statements = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    event.listen(client.app.state.engine, 'before_cursor_execute', record)
    try:
        assert map_data(client)['matched_count'] == 1
    finally:
        event.remove(client.app.state.engine, 'before_cursor_execute', record)
    assert len(statements) == 3  # read BEGIN, count, limited feature query
    manifest = json.loads((STATIC / 'vendor/manifest.json').read_text())
    for name, item in manifest.items():
        assert hashlib.sha256((STATIC / 'vendor' / name).read_bytes()).hexdigest() == item['sha256']
