"""HTTP/API and HTML integration tests against migrated temporary archives."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import Session

from wardriving.app import create_app
from wardriving.cli import upgrade_database
from wardriving.config import Settings, STATIC
from wardriving.models import ImportIssue, ScanSession
from wardriving.services import imports, queries
from wardriving.services.storage import importer_lock

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / 'tests/fixtures/netstumbler'
SOURCE = (FIX / 'observation-history.txt').read_bytes()
HEADER = b'\n'.join(SOURCE.splitlines()[:4]) + b'\n'
ROW = SOURCE.splitlines()[4]


@contextmanager
def application(tmp_path, **overrides):
    path = tmp_path / 'archive.sqlite3'
    upgrade_database(path)
    app = create_app(Settings(database_path=path, **overrides))
    with TestClient(app, base_url='http://127.0.0.1', raise_server_exceptions=False) as client:
        token = client.get('/api/csrf').json()['csrf_token']
        client.headers['x-csrf-token'] = token
        yield client


@pytest.fixture
def client(tmp_path):
    with application(tmp_path) as client:
        yield client


def upload(client, data=SOURCE, name='scan.txt', **options):
    return client.post('/api/imports', files={'file': (name, data, 'text/plain')}, data=options)


@pytest.mark.parametrize('source,observations,networks,gps', [
    ('sample_data/session1', 44, 44, 'all'),
    ('sample_data/session7-nogps.txt', 1313, 197, 'none'),
])
def test_fixture_uploads_and_session_detail(client, source, observations, networks, gps):
    response = upload(client, (ROOT / source).read_bytes(), name=Path(source).name)
    assert response.status_code == 201, response.text
    result = response.json()
    assert result['status'] == 'ready'
    assert result['counts']['observation_count'] == observations
    assert result['counts']['network_count'] == networks
    assert result['gps_coverage'] == gps
    detail = client.get(f"/api/sessions/{result['session_id']}").json()
    assert detail['counts'] == result['counts']
    assert detail['observed_start_at'].endswith('Z')
    assert detail['bounds'] is None if gps == 'none' else detail['bounds']['west'] < 0
    assert 'source_storage_key' not in detail
    assert 'source_sha256' not in detail
    assert detail['parser_version'] == 'netstumbler-text-v1'
    assert client.get('/api/sessions').json()['total'] == 1


def test_reupload_returns_existing_session_and_options_do_not_reprocess(client):
    first = upload(client).json()
    second = upload(client, name='renamed.ns1', strict='true')
    assert second.status_code == 200
    assert second.json()['already_imported'] is True
    assert second.json()['session_id'] == first['session_id']
    assert client.get('/api/sessions').json()['total'] == 1


def test_invalid_content_failed_status_and_explicit_retry(client):
    source = HEADER + ROW.replace(b'Alpha', b'Caf\xe9')
    first = upload(client, source)
    assert first.status_code == 422
    assert first.json()['status'] == 'failed'
    id_ = first.json()['session_id']
    assert client.get('/api/sessions').json()['total'] == 0
    assert client.get('/api/sessions?status=failed').json()['total'] == 1
    assert client.get(f'/api/sessions/{id_}/networks').json()['items'] == []
    assert client.get(f'/api/sessions/{id_}').json()['bounds'] is None
    conflict = upload(client, source, encoding='cp1252')
    assert conflict.status_code == 409
    assert conflict.json()['error'] == 'retry_required'
    assert conflict.json()['session_id'] == id_
    retried = upload(client, source, encoding='cp1252', retry_failed='true')
    assert retried.status_code == 201
    assert retried.json()['session_id'] == id_
    assert retried.json()['status'] == 'ready'


def test_best_effort_strict_warning_and_issue_pagination(client):
    result = upload(client, HEADER + ROW + b'\nbad\nbad\nbad').json()
    assert result['status'] == 'ready_with_warnings'
    assert result['counts']['rejected_row_count'] == 3
    id_ = result['session_id']
    page = client.get(f'/api/sessions/{id_}/issues?page=2&limit=1').json()
    assert page['total'] == 3
    assert page['items'][0]['line_number'] == 7
    assert page['omitted_issue_count'] == 0
    strict = upload(client, HEADER + ROW + b'\nbad', strict='true')
    assert strict.status_code == 422
    assert strict.json()['status'] == 'failed'
    assert strict.json()['counts']['observation_count'] == 0
    bad_gps = ROW.replace(b'N 10.0000000', b'N 999.0000000')
    warning = upload(client, HEADER + bad_gps, strict='true')
    assert warning.status_code == 201
    assert warning.json()['status'] == 'ready_with_warnings'


def test_date_override(client):
    header = b'\n'.join(HEADER.splitlines()[:3]) + b'\n'
    response = upload(client, header + ROW, date_override='2022-01-02')
    assert response.status_code == 201
    id_ = response.json()['session_id']
    detail = client.get(f'/api/sessions/{id_}').json()
    assert detail['observed_start_at'] == '2022-01-02T10:00:00Z'


@pytest.mark.parametrize('data', [b'', b'garbage', b'NetS\x00binary'])
def test_unsupported_upload_not_empty_success(client, data):
    response = upload(client, data)
    assert response.status_code == 415
    assert client.get('/api/sessions?status=all').json()['total'] == 0


def test_private_single_file_upload_options(client):
    assert upload(client, encoding='made-up').status_code == 422
    assert upload(client, format_id='ns1').status_code == 422
    assert upload(client, strict='not-a-bool').status_code == 422
    assert upload(client, unexpected='option').status_code == 422
    assert client.post('/api/imports', json={'file': 'x'}).status_code == 415
    assert client.post('/api/imports', data={'encoding': 'utf-8'},
                       files={'other': ('x', SOURCE)}).status_code == 422
    response = client.post('/api/imports', files=[('file', ('one', SOURCE)), ('file', ('two', SOURCE))])
    assert response.status_code == 400
    assert client.get('/api/sessions?status=all').json()['total'] == 0


def test_file_byte_limit_and_whole_request_limit(tmp_path):
    with application(tmp_path, max_upload_bytes=100) as client:
        response = upload(client)
        assert response.status_code == 413  # within multipart overhead but file itself too large
        assert client.post('/api/imports', content=b'x' * 70000,
                           headers={'content-type': 'multipart/form-data; boundary=x'}).status_code == 413
        assert client.get('/api/sessions?status=all').json()['total'] == 0
        assert not list((client.app.state.imports.storage.root / 'tmp').iterdir())


def test_streamed_body_limit_without_content_length(tmp_path):
    with application(tmp_path, max_upload_bytes=100) as client:
        consumed = []
        messages = [
            {'type': 'http.request', 'body': b'--x\r\nContent-Disposition: form-data; name="file"; filename="x"\r\n\r\n', 'more_body': True},
            {'type': 'http.request', 'body': b'x' * 40000, 'more_body': True},
            {'type': 'http.request', 'body': b'x' * 40000, 'more_body': True},
            {'type': 'http.request', 'body': b'never read', 'more_body': False},
        ]
        sent = []
        async def exercise():
            async def receive():
                consumed.append(1)
                return messages.pop(0)
            async def send(message):
                sent.append(message)
            await client.app({'type': 'http', 'http_version': '1.1', 'method': 'POST',
                'scheme': 'http', 'path': '/api/imports', 'raw_path': b'/api/imports',
                'query_string': b'', 'root_path': '',
                'headers': [(b'host', b'127.0.0.1'), (b'content-type', b'multipart/form-data; boundary=x')],
                'server': ('127.0.0.1', 80), 'client': ('127.0.0.1', 1234)}, receive, send)
        asyncio.run(exercise())
        assert next(m['status'] for m in sent if m['type'] == 'http.response.start') == 413
        assert len(consumed) == 3
        assert client.get('/api/sessions?status=all').json()['total'] == 0


def test_csrf_cookie_origin_and_hosts(client):
    cookie = client.get('/api/csrf').headers['set-cookie']
    assert 'HttpOnly' in cookie and 'SameSite=strict' in cookie
    token = client.headers.pop('x-csrf-token')
    assert upload(client).status_code == 403
    assert upload(client, csrf_token='ü' * 43).status_code == 403
    assert upload(client, csrf_token=token).status_code == 201
    client.headers['x-csrf-token'] = token
    for headers in ({'origin': 'https://evil.example'}, {'origin': 'null'},
                    {'origin': 'http://localhost'}, {'sec-fetch-site': 'cross-site'}):
        response = client.post('/api/imports', files={'file': ('x', SOURCE)}, headers=headers)
        assert response.status_code == 403
    assert client.post('/api/imports', files={'file': ('x', SOURCE)},
                       headers={'origin': 'http://127.0.0.1'}).status_code == 200
    for host in ('evil.example', '127.0.0.1.evil.example', 'user@localhost', 'localhost:99999'):
        assert client.get('/health', headers={'host': host}).status_code == 400
    assert client.get('/health', headers={'host': 'localhost:8000'}).status_code == 200
    assert client.get('/health', headers={'host': '[::1]:8000'}).status_code == 200
    assert 'access-control-allow-origin' not in client.get('/api/sessions', headers={'origin': 'https://evil.example'}).headers


@pytest.mark.parametrize('query', ['page=0', 'limit=201', 'limit=0', 'status=bogus',
                                  'start=2020-01-01', 'start=2021-01-01T00:00:00Z&end=2020-01-01T00:00:00Z'])
def test_invalid_pagination_and_time_filters(client, query):
    response = client.get('/api/sessions?' + query)
    assert response.status_code == 422
    assert response.json()['error'] == 'validation'


def test_sessions_pagination_search_and_utc_time_range(client):
    for name in ('observation-history.txt', 'ssid-identities.txt', 'later-session.txt'):
        assert upload(client, (FIX / name).read_bytes(), name=name).status_code == 201
    first = client.get('/api/sessions?limit=1').json()
    second = client.get('/api/sessions?limit=1&page=2').json()
    assert first['total'] == second['total'] == 3
    assert first['items'][0]['id'] > second['items'][0]['id']
    assert client.get('/api/sessions', params={'q': 'later-session'}).json()['total'] == 1
    assert client.get('/api/sessions', params={'q': "%' OR 1=1 --"}).json()['total'] == 0
    assert client.get('/api/sessions', params={'start': '2020-01-03T10:00:00Z',
        'end': '2020-01-04T00:00:00Z'}).json()['total'] == 1
    assert client.get('/api/sessions', params={'end': '2020-01-03T10:00:00Z'}).json()['total'] == 2
    assert client.get('/sessions?q=&start=&end=&status=all').status_code == 200


def test_network_search_observation_details_and_mac_history(client):
    first = upload(client, (FIX / 'ssid-identities.txt').read_bytes()).json()['session_id']
    upload(client, (FIX / 'later-session.txt').read_bytes())
    page = client.get(f'/api/sessions/{first}/networks?limit=2').json()
    assert page['total'] == 4 and len(page['items']) == 2
    renamed = client.get(f'/api/sessions/{first}/networks?q=Renamed').json()
    assert renamed['total'] == 2
    assert len({item['mac'] for item in renamed['items']}) == 2
    all_networks = client.get(f'/api/sessions/{first}/networks').json()['items']
    assert sum(item['ssid'] == '' for item in all_networks) == 1
    network = next(item for item in all_networks if item['ssid'] == 'Alpha')
    history = client.get(f"/api/macs/{network['mac_id']}").json()
    assert history['total'] == 3
    assert {item['ssid'] for item in history['items']} == {'Alpha', 'Renamed', 'Later name'}
    assert client.get(f"/api/sessions/{first}/networks?q=02:00:00:00:00:01").json()['total'] == 2
    assert client.get(f"/macs/{network['mac_id']}").status_code == 200
    assert client.get(f"/networks/{network['id']}").status_code == 200


def test_observations_are_paginated_and_not_mac_ssid_filtered(client):
    id_ = upload(client).json()['session_id']
    network = client.get(f'/api/sessions/{id_}/networks').json()['items'][0]
    assert network['observation_count'] == 4
    assert network['channels'] == [6]
    first = client.get(f"/api/networks/{network['id']}/observations?limit=1").json()
    assert first['total'] == 4
    assert first['items'][0]['occurrence_count'] == 2
    assert first['items'][0]['source_line_number'] == 5
    assert first['items'][0]['observed_at'].endswith('Z')
    assert 'raw_fields' not in first['items'][0]
    assert first['items'][0]['flags_raw'] == '0411'
    assert first['items'][0]['channel_bits_raw'] == '00000040'
    assert first['items'][0]['beacon_interval_raw'] == 100
    assert first['items'][0]['data_rate_raw'] == 540
    second = client.get(f"/api/networks/{network['id']}/observations?limit=1&page=2").json()
    assert second['items'][0]['id'] != first['items'][0]['id']


def test_no_gps_and_mixed_gps_pages_and_bounds(client):
    for name, coverage in [('no-gps.txt', 'none'), ('mixed-gps.txt', 'partial')]:
        id_ = upload(client, (FIX / name).read_bytes()).json()['session_id']
        detail = client.get(f'/api/sessions/{id_}').json()
        html = client.get(f'/sessions/{id_}')
        assert html.status_code == 200
        assert detail['gps_coverage'] == coverage
        if coverage == 'none':
            assert 'No GPS locations in this session' in html.text
            assert detail['bounds'] is None
        else:
            assert 'mixed GPS coverage' in html.text
            assert detail['bounds'] == {'west': -20, 'south': -10, 'east': 20, 'north': 10}
        network = client.get(f'/api/sessions/{id_}/networks').json()['items'][0]
        observations = client.get(f"/api/networks/{network['id']}/observations").json()
        assert observations['items'][0]['latitude'] is None
        assert observations['items'][0]['longitude'] is None


def test_html_upload_redirect_csrf_hidden_and_failed_result(client):
    page = client.get('/sessions')
    assert 'name="csrf_token"' in page.text
    assert 'enctype="multipart/form-data"' in page.text
    response = client.post('/imports', files={'file': ('scan.txt', SOURCE)},
                           follow_redirects=False)
    assert response.status_code == 303
    assert response.headers['location'] == '/sessions/1'
    again = client.post('/imports', files={'file': ('same.txt', SOURCE)}, follow_redirects=False)
    assert again.headers['location'] == '/sessions/1?already_imported=1'
    assert 'already imported' in client.get(again.headers['location']).text
    failed = client.post('/imports', files={'file': ('empty', HEADER)})
    assert failed.status_code == 422
    assert 'Import failed' in failed.text and '/sessions/2' in failed.text


def test_html_autoescapes_ssid_filename_and_diagnostics(client):
    xss = b'<script>alert(1)</script>'
    # The slash in a filename is intentionally removed by filename sanitization;
    # use an HTML attribute payload without path separators for the filename.
    name = '<img src=x onerror=alert(1)>.txt'
    id_ = upload(client, HEADER + ROW.replace(b'Alpha', xss), name=name).json()['session_id']
    network = client.get(f'/api/sessions/{id_}/networks').json()['items'][0]
    with Session(client.app.state.engine) as db, db.begin():
        db.add(ImportIssue(session_id=id_, severity='warning', code='example', message=xss.decode()))
    for path in ('/sessions', f'/sessions/{id_}', f"/networks/{network['id']}",
                 f"/macs/{network['mac_id']}", f'/sessions/{id_}/issues'):
        response = client.get(path)
        assert response.status_code == 200
        assert '<script>alert(1)</script>' not in response.text
        if path == '/sessions':
            assert '&lt;img src=x onerror=alert(1)&gt;.txt' in response.text
        else:
            assert '&lt;script&gt;alert(1)&lt;/script&gt;' in response.text
        assert '<img src=x' not in response.text
    assert 'frame-ancestors' in response.headers['content-security-policy']
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['x-content-type-options'] == 'nosniff'


@pytest.mark.parametrize('path', ['/api/sessions/999', '/api/sessions/999/issues',
                                  '/api/sessions/999/networks', '/api/networks/999/observations',
                                  '/api/macs/999', '/sessions/999', '/networks/999', '/macs/999'])
def test_missing_resources(client, path):
    assert client.get(path).status_code == 404


def test_ready_only_network_visibility_and_busy_upload(client):
    id_ = upload(client).json()['session_id']
    network = client.get(f'/api/sessions/{id_}/networks').json()['items'][0]
    with Session(client.app.state.engine) as db, db.begin():
        db.get(ScanSession, id_).status = 'processing'
    assert client.get('/api/sessions').json()['total'] == 0
    assert client.get(f'/api/sessions/{id_}/networks').json()['items'] == []
    assert client.get(f"/api/networks/{network['id']}/observations").status_code == 404
    assert client.get(f"/api/macs/{network['mac_id']}").json()['items'] == []
    with importer_lock(client.app.state.engine):
        response = upload(client)
        assert response.status_code == 409
        assert response.json()['error'] == 'busy'
        with Session(client.app.state.engine) as db:
            assert db.get(ScanSession, id_).status == 'processing'


def test_formats_health_static_and_originals_are_private(client):
    assert client.get('/health').json() == {'status': 'ok'}
    formats = client.get('/api/formats').json()
    assert [f['id'] for f in formats if f['supported']] == ['netstumbler_text']
    assert client.get('/static/css/app.css').status_code == 200
    assert client.get('/static/../wardriving.sqlite3').status_code == 404
    assert client.get('/sources/' + 'a' * 64).status_code == 404
    assert client.get('/openapi.json').status_code == 200


def test_startup_requires_existing_migrated_db_and_factory_has_no_io(tmp_path):
    settings = Settings(database_path=tmp_path / 'missing.db')
    app = create_app(settings)
    assert not settings.database_path.exists()
    assert not settings.storage_root.exists()
    with pytest.raises(RuntimeError, match='Initialize'):
        with TestClient(app, base_url='http://127.0.0.1'):
            pass
    assert not settings.database_path.exists()
    with pytest.raises(ValueError, match='static'):
        Settings(database_path=STATIC / 'secret.db')
    with pytest.raises(ValueError, match='static'):
        Settings(database_path=tmp_path / 'other.db', storage_root=STATIC / 'sources')


def test_startup_recovers_interrupted_session(tmp_path):
    with application(tmp_path) as client:
        id_ = upload(client, HEADER).json()['session_id']
        with Session(client.app.state.engine) as db, db.begin():
            db.get(ScanSession, id_).status = 'processing'
        settings = client.app.state.settings
    with TestClient(create_app(settings), base_url='http://127.0.0.1') as client:
        result = client.get(f'/api/sessions/{id_}').json()
        assert result['status'] == 'failed'
        assert result['error_summary'] == 'interrupted_import'


def test_api_errors_do_not_leak_sql_or_filesystem_paths(client, monkeypatch):
    from sqlalchemy.exc import OperationalError
    def unavailable(*args, **kwargs):
        raise OperationalError('private SQL /home/private/archive', {}, RuntimeError('secret'))
    monkeypatch.setattr(queries, 'sessions', unavailable)
    response = client.get('/api/sessions')
    assert response.status_code == 503
    assert 'secret' not in response.text and '/home/private' not in response.text
    assert response.json()['error'] == 'database'


def test_channel_summary_is_bounded_and_network_pagination_is_disjoint(client):
    rows = []
    for channel in range(1, 41):
        fields = ROW.split(b'\t')
        fields[12] = str(channel).encode()
        rows.append(b'\t'.join(fields))
    id_ = upload(client, HEADER + b'\n'.join(rows)).json()['session_id']
    network = client.get(f'/api/sessions/{id_}/networks').json()['items'][0]
    assert network['observation_count'] == 40
    assert network['channels'] == list(range(1, 33))
    assert network['channels_truncated'] is True
    id_ = upload(client, (FIX / 'ssid-identities.txt').read_bytes()).json()['session_id']
    first = client.get(f'/api/sessions/{id_}/networks?limit=2').json()
    second = client.get(f'/api/sessions/{id_}/networks?limit=2&page=2').json()
    assert first['total'] == second['total'] == 4
    assert {row['id'] for row in first['items']}.isdisjoint(row['id'] for row in second['items'])


def test_import_does_not_block_event_loop_and_competitor_gets_busy(client, monkeypatch):
    started, release = Event(), Event()
    real = imports._flush_batch
    def paused(*args):
        started.set()
        assert release.wait(10)
        return real(*args)
    monkeypatch.setattr(imports, '_flush_batch', paused)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(upload, client)
        assert started.wait(10)
        try:
            assert pool.submit(client.get, '/health').result(timeout=3).status_code == 200
            assert pool.submit(upload, client).result(timeout=3).status_code == 409
        finally:
            release.set()
        assert first.result(timeout=10).status_code == 201


def test_startup_defers_recovery_when_importer_lock_is_live(tmp_path):
    with application(tmp_path) as client:
        id_ = upload(client, HEADER).json()['session_id']
        settings = client.app.state.settings
        with Session(client.app.state.engine) as db, db.begin():
            db.get(ScanSession, id_).status = 'processing'
        with importer_lock(client.app.state.engine):
            with TestClient(create_app(settings), base_url='http://127.0.0.1') as second:
                assert second.get('/health').status_code == 200
                assert second.get(f'/api/sessions/{id_}').json()['status'] == 'processing'


def test_query_count_is_bounded_by_page_not_networks(client):
    id_ = upload(client, (ROOT / 'sample_data/session7-nogps.txt').read_bytes()).json()['session_id']
    statements = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    event.listen(client.app.state.engine, 'before_cursor_execute', record)
    try:
        response = client.get(f'/api/sessions/{id_}/networks?limit=50')
    finally:
        event.remove(client.app.state.engine, 'before_cursor_execute', record)
    assert response.status_code == 200
    assert len(response.json()['items']) == 50
    assert response.json()['total'] == 197
    assert len(statements) <= 5  # resource lookup, count, aggregate page, channels
