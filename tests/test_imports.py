"""M3 uses real migrated file databases and the shared public service."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from threading import Event

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from wardriving.cli import main, upgrade_database
from wardriving.db import create_db_engine, sqlite_url
from wardriving.models import MacAddress, Observation, ScanSession, SessionNetwork
from wardriving.parsers.base import ParseOptions, ParsedObservation
from wardriving.services import imports
from wardriving.services.imports import ImportOptions, ImportService
from wardriving.services.storage import ImportProblem, importer_lock

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / 'tests/fixtures/netstumbler'
SOURCE = (FIX / 'observation-history.txt').read_bytes()
HEADER = b'\n'.join(SOURCE.splitlines()[:4]) + b'\n'
ROW = SOURCE.splitlines()[4]


@pytest.fixture
def service(tmp_path):
    path = tmp_path / 'archive.db'
    upgrade_database(path)
    engine = create_db_engine(sqlite_url(path))
    yield ImportService(engine, tmp_path / 'private')
    engine.dispose()


def table_count(service, table):
    with Session(service.engine) as db:
        return db.scalar(select(func.count()).select_from(table))


def assert_empty_data(service):
    for table in (Observation, SessionNetwork, MacAddress):
        assert table_count(service, table) == 0


@pytest.mark.parametrize('name,networks,observations,duplicates,located,span', [
    ('session1', 44, 44, 0, 44, 79),
    ('session7-nogps.txt', 197, 1313, 49, 0, 518),
    ('session7-nogps-subsample.txt', 48, 180, 20, 0, 217),
])
def test_supplied_fixture_imports(service, name, networks, observations, duplicates, located, span):
    result = service.import_path(ROOT / 'sample_data' / name)
    assert result.status == 'ready'
    assert result.duration_seconds == span
    assert result.counts['network_count'] == networks
    assert result.counts['observation_count'] == observations
    assert result.counts['duplicate_row_count'] == duplicates
    assert result.counts['located_observation_count'] == located
    assert result.counts['source_row_count'] == observations + duplicates
    with Session(service.engine) as db:
        assert db.scalar(select(func.sum(Observation.occurrence_count))) == observations + duplicates
        capture = db.get(ScanSession, result.session_id)
        assert capture.header_date == date(2012, 6, 29)
        assert capture.source_creator == 'Network Stumbler Version 0.4.0'
        original = service.storage.root / capture.source_storage_key
        assert original.read_bytes() == (ROOT / 'sample_data' / name).read_bytes()
        assert original.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize('batch_size', [1, 2, 200])
def test_exact_dedupe_across_batches_and_reupload(service, batch_size):
    options = ImportOptions(batch_size=batch_size)
    result = service.import_stream(BytesIO(SOURCE), '../../unsafe\\scan.txt', options)
    assert result.counts['observation_count'] == 4
    assert result.counts['duplicate_row_count'] == 1
    again = service.import_stream(BytesIO(SOURCE), 'different-name.ns1', replace(options, strict=True))
    assert again.already_imported
    assert again.session_id == result.session_id
    assert table_count(service, ScanSession) == 1
    with Session(service.engine) as db:
        capture = db.get(ScanSession, result.session_id)
        assert capture.original_filename == capture.display_name == 'scan.txt'
        rows = db.scalars(select(Observation).order_by(Observation.id)).all()
        assert rows[0].occurrence_count == 2
        assert rows[0].source_line_number == 5
        assert rows[0].raw_fields[2] == '( Alpha )'
    assert not list((service.storage.root / 'tmp').iterdir())
    assert len(list((service.storage.root / 'sources').iterdir())) == 1


def test_cross_session_mac_identity_and_no_cross_session_dedupe(service):
    for filename in ('ssid-identities.txt', 'later-session.txt'):
        assert service.import_path(FIX / filename).status == 'ready'
    assert table_count(service, ScanSession) == 2
    assert table_count(service, MacAddress) == 3
    assert table_count(service, SessionNetwork) == 5
    assert table_count(service, Observation) == 5


def test_subsample_is_separate_session_with_shared_macs(service):
    service.import_path(ROOT / 'sample_data/session7-nogps.txt')
    service.import_path(ROOT / 'sample_data/session7-nogps-subsample.txt')
    assert table_count(service, ScanSession) == 2
    assert table_count(service, MacAddress) == 197
    assert table_count(service, SessionNetwork) == 245
    assert table_count(service, Observation) == 1493


@pytest.mark.parametrize('strict', [False, True])
def test_best_effort_strict_and_diagnostic_cap(service, strict):
    source = HEADER + ROW + b'\nbad\nbad\nbad\n'
    result = service.import_stream(BytesIO(source), 'test', ImportOptions(
        strict=strict, max_issues=1, batch_size=1))
    if strict:
        assert result.status == 'failed'
        assert result.counts['error_count'] == 1
        assert_empty_data(service)
    else:
        assert result.status == 'ready_with_warnings'
        assert result.counts['accepted_row_count'] == 1
        assert result.counts['rejected_row_count'] == 3
        assert result.counts['source_row_count'] == 4
        assert result.counts['error_count'] == 3
        assert result.counts['omitted_issue_count'] == 2
        assert result.counts['observation_count'] == 1
    assert len(result.issues) == 1
    assert result.issues[0]['line_number'] == 6


def test_optional_warning_survives_strict_mode_and_zero_details(service):
    bad_gps = ROW.replace(b'N 10.0000000', b'N 999.0000000')
    result = service.import_stream(BytesIO(HEADER + bad_gps), 'gps',
                                  ImportOptions(strict=True, max_issues=0))
    assert result.status == 'ready_with_warnings'
    assert result.counts['warning_count'] == result.counts['omitted_issue_count'] == 1
    assert result.counts['rejected_row_count'] == 0
    assert result.gps_coverage == 'none'
    assert result.issues == []


@pytest.mark.parametrize('suffix', [b'\n# $DateGMT: not-a-date\n', b'\n\xff'])
def test_fatal_after_flushed_batch_rolls_back_everything(service, suffix):
    result = service.import_stream(BytesIO(HEADER + ROW + suffix), 'fatal', ImportOptions(batch_size=1))
    assert result.status == 'failed'
    assert result.counts['observation_count'] == 0
    assert result.counts['error_count'] >= 1
    assert_empty_data(service)
    assert table_count(service, ScanSession) == 1
    with Session(service.engine) as db:
        capture = db.get(ScanSession, result.session_id)
        assert capture.error_summary
        assert (service.storage.root / capture.source_storage_key).exists()


def test_retry_requires_explicit_option_and_reuses_id(service):
    data = HEADER + ROW.replace(b'Alpha', b'Caf\xe9')
    failed = service.import_stream(BytesIO(data), 'legacy')
    assert failed.status == 'failed'
    with pytest.raises(ImportProblem, match='explicit retry') as error:
        service.import_stream(BytesIO(data), 'legacy', ImportOptions(parser=ParseOptions(encoding='cp1252')))
    assert error.value.session_id == failed.session_id
    retried = service.import_stream(BytesIO(data), 'legacy', ImportOptions(
        parser=ParseOptions(encoding='cp1252'), retry_failed=True))
    assert retried.status == 'ready'
    assert retried.session_id == failed.session_id
    assert retried.counts['error_count'] == 0
    assert retried.issues == []
    with Session(service.engine) as db:
        assert db.scalar(select(SessionNetwork.ssid)) == 'Café'


@pytest.mark.parametrize('data,code', [(b'garbage', 'unsupported_format'),
                                       (b'NetS\x00binary', 'unsupported_format'),
                                       (SOURCE, 'too_large')])
def test_rejection_before_reservation_cleans_temp(service, data, code):
    options = ImportOptions(max_bytes=10) if code == 'too_large' else ImportOptions()
    with pytest.raises(ImportProblem) as error:
        service.import_stream(BytesIO(data), 'source', options)
    assert error.value.code == code
    assert table_count(service, ScanSession) == 0
    assert not list((service.storage.root / 'tmp').iterdir())
    assert not list((service.storage.root / 'sources').iterdir())


@pytest.mark.parametrize('data', [HEADER, HEADER + b'bad\n'])
def test_zero_accepted_is_failed_not_empty_success(service, data):
    result = service.import_stream(BytesIO(data), 'empty')
    assert result.status == 'failed'
    assert result.counts['observation_count'] == 0
    assert_empty_data(service)


def test_injected_persistence_failure_preserves_existing_macs(service, monkeypatch):
    service.import_path(FIX / 'later-session.txt')
    real = imports._flush_batch
    def fail_after_write(*args):
        real(*args)
        raise RuntimeError('internal details that must not leak')
    monkeypatch.setattr(imports, '_flush_batch', fail_after_write)
    result = service.import_path(FIX / 'ssid-identities.txt', ImportOptions(batch_size=1))
    assert result.status == 'failed'
    assert 'internal details' not in json.dumps(result.to_dict())
    assert table_count(service, MacAddress) == 1
    assert table_count(service, SessionNetwork) == 1
    assert table_count(service, Observation) == 1


@pytest.mark.parametrize('batch_size', [1, 200])
def test_fingerprint_collision_is_fatal(service, monkeypatch, batch_size):
    monkeypatch.setattr(ParsedObservation, 'record_fingerprint', property(lambda self: 'f' * 64))
    result = service.import_stream(BytesIO(SOURCE), 'collision', ImportOptions(batch_size=batch_size))
    assert result.status == 'failed'
    assert any(i['code'] == 'fingerprint_collision' for i in result.issues)
    assert_empty_data(service)


def test_recovery_requires_retry_and_cleanup_only_removes_generated_orphans(service):
    failed = service.import_stream(BytesIO(HEADER + b'bad'), 'test', ImportOptions(max_issues=0))
    with Session(service.engine) as db, db.begin():
        capture = db.get(ScanSession, failed.session_id)
        capture.status = 'processing'
        capture.error_count = 0
    assert service.recover_interrupted() == 1
    recovered = service.result(failed.session_id)
    assert recovered.status == 'failed'
    assert recovered.error_summary == 'interrupted_import'
    assert recovered.issues == []
    assert recovered.counts['omitted_issue_count'] >= 1
    assert service.recover_interrupted() == 0
    with pytest.raises(ImportProblem, match='retry'):
        service.import_stream(BytesIO(HEADER + b'bad'), 'test')
    (service.storage.root / 'tmp/upload-orphan').write_bytes(b'x')
    (service.storage.root / 'sources' / ('0' * 64)).write_bytes(b'orphan')
    (service.storage.root / 'sources/unknown-name').write_bytes(b'keep')
    assert service.cleanup_storage() == 2
    assert (service.storage.root / 'sources/unknown-name').exists()
    assert len(list((service.storage.root / 'sources').iterdir())) == 2  # failed original retained


def test_competing_import_and_recovery_are_bounded_and_safe(service, monkeypatch):
    started, release = Event(), Event()
    real = imports._flush_batch
    def paused(*args):
        started.set()
        assert release.wait(10)
        return real(*args)
    monkeypatch.setattr(imports, '_flush_batch', paused)
    second = ImportService(service.engine, service.storage.root)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(service.import_stream, BytesIO(SOURCE), 'first')
        assert started.wait(10)
        try:
            for operation in (lambda: second.import_stream(BytesIO(SOURCE), 'second'),
                              second.recover_interrupted, second.cleanup_storage):
                with pytest.raises(ImportProblem) as error:
                    operation()
                assert error.value.code == 'busy'
        finally:
            release.set()
        result = future.result(timeout=10)
    assert result.status == 'ready'
    again = second.import_stream(BytesIO(SOURCE), 'second')
    assert again.already_imported
    assert again.session_id == result.session_id
    assert table_count(service, ScanSession) == 1


def test_cross_process_lock(service):
    with importer_lock(service.engine):
        process = subprocess.run([sys.executable, '-m', 'wardriving.cli', 'recover-imports',
            '--db', service.engine.url.database, '--storage', str(service.storage.root), '--json'],
            cwd=ROOT, capture_output=True, text=True, timeout=10)
    assert process.returncode == 1
    assert json.loads(process.stdout)['error'] == 'busy'


def test_process_crash_rolls_back_and_releases_lock(service):
    script = '''
import os, sys
from wardriving.db import create_db_engine, sqlite_url
from wardriving.services import imports
from wardriving.services.imports import ImportService, ImportOptions
real = imports._flush_batch
def crash(*args):
    real(*args)
    os._exit(17)
imports._flush_batch = crash
engine = create_db_engine(sqlite_url(sys.argv[1]))
ImportService(engine, sys.argv[2]).import_path(sys.argv[3], ImportOptions(batch_size=1))
'''
    process = subprocess.run([sys.executable, '-c', script, service.engine.url.database,
                              str(service.storage.root), str(FIX / 'observation-history.txt')],
                             cwd=ROOT, timeout=10)
    assert process.returncode == 17
    assert service.recover_interrupted() == 1
    assert_empty_data(service)
    with pytest.raises(ImportProblem, match='explicit retry'):
        service.import_path(FIX / 'observation-history.txt')
    retried = service.import_path(FIX / 'observation-history.txt', ImportOptions(retry_failed=True))
    assert retried.status == 'ready'
    assert retried.counts['observation_count'] == 4
    assert service.cleanup_storage() == 1  # orphaned staging file from os._exit


def test_batch_queries_and_commits_not_per_row(service):
    statements = []
    commits = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    def committed(conn):
        commits.append(1)
    event.listen(service.engine, 'before_cursor_execute', record)
    event.listen(service.engine, 'commit', committed)
    try:
        result = service.import_path(ROOT / 'sample_data/session7-nogps.txt')
    finally:
        event.remove(service.engine, 'before_cursor_execute', record)
        event.remove(service.engine, 'commit', committed)
    assert result.status == 'ready'
    assert sum(s.lstrip().upper().startswith('SELECT') for s in statements) < 40
    assert len(statements) < 100
    assert len(commits) <= 3


def test_cli_import_inspect_and_retry_result_json(service, capsys):
    args = ['--db', service.engine.url.database, '--storage', str(service.storage.root), '--json']
    assert main(['import', str(FIX / 'mixed-gps.txt'), *args]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first['status'] == 'ready'
    assert first['gps_coverage'] == 'partial'
    assert main(['inspect-session', str(first['session_id']), *args]) == 0
    assert json.loads(capsys.readouterr().out)['counts']['observation_count'] == 3
    assert main(['import', str(FIX / 'mixed-gps.txt'), *args]) == 0
    assert json.loads(capsys.readouterr().out)['already_imported'] is True


def test_format_override_cannot_bypass_detection(service):
    with pytest.raises(ImportProblem) as error:
        service.import_stream(BytesIO(SOURCE), 'scan', ImportOptions(format_id='ns1'))
    assert error.value.code == 'unsupported_format'
    assert table_count(service, ScanSession) == 0


def test_service_reports_missing_input_without_reservation(service, tmp_path):
    with pytest.raises(ImportProblem) as error:
        service.import_path(tmp_path / 'missing')
    assert error.value.code == 'read_error'
    assert table_count(service, ScanSession) == 0


def test_cli_missing_db_and_unsupported_file_are_safe(tmp_path, capsys, service):
    assert main(['import', str(FIX / 'no-gps.txt'), '--db', str(tmp_path / 'missing.db'), '--json']) == 1
    assert json.loads(capsys.readouterr().out)['error'] == 'database'
    bad = tmp_path / 'bad'
    bad.write_bytes(b'unknown')
    assert main(['import', str(bad), '--db', service.engine.url.database,
                 '--storage', str(service.storage.root), '--json']) == 1
    assert json.loads(capsys.readouterr().out)['error'] == 'unsupported_format'


def test_cli_refuses_unrelated_database_without_traceback(tmp_path, capsys):
    import sqlite3
    path = tmp_path / 'unrelated.db'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE original (id INTEGER)')
    assert main(['init-db', str(path)]) == 1
    assert 'not empty' in capsys.readouterr().out


def test_cli_date_override_and_strict_retry(service, tmp_path, capsys):
    path = tmp_path / 'undated.txt'
    path.write_bytes(b'\n'.join(HEADER.splitlines()[:3]) + b'\n' + ROW)
    args = ['--db', service.engine.url.database, '--storage', str(service.storage.root), '--json']
    assert main(['import', str(path), '--strict', *args]) == 1
    failed = json.loads(capsys.readouterr().out)
    assert failed['status'] == 'failed'
    assert main(['import', str(path), '--date', '2022-03-04', '--retry-failed', *args]) == 0
    ready = json.loads(capsys.readouterr().out)
    assert ready['session_id'] == failed['session_id']
    assert ready['status'] == 'ready'
    with Session(service.engine) as db:
        assert db.scalar(select(Observation.observed_at)).date() == date(2022, 3, 4)


def test_insecure_storage_is_refused(service, tmp_path):
    directory = tmp_path / 'public'
    directory.mkdir(mode=0o755)
    with pytest.raises(ImportProblem, match='private'):
        ImportService(service.engine, directory)


def test_retained_source_corruption_is_not_overwritten(service):
    failed = service.import_stream(BytesIO(HEADER + b'bad'), 'test')
    with Session(service.engine) as db:
        key = db.get(ScanSession, failed.session_id).source_storage_key
    retained = service.storage.root / key
    retained.write_bytes(b'corruption')
    with pytest.raises(ImportProblem, match='integrity'):
        service.import_stream(BytesIO(HEADER + b'bad'), 'test', ImportOptions(retry_failed=True))
    assert retained.read_bytes() == b'corruption'
    assert service.result(failed.session_id).status == 'failed'


def test_numeric_optional_field_outside_sqlite_integer_range(service):
    fields = ROW.split(b'\t')
    fields[10] = b'9' * 100
    result = service.import_stream(BytesIO(HEADER + b'\t'.join(fields)), 'large-integer')
    assert result.status == 'ready_with_warnings'
    with Session(service.engine) as db:
        row = db.scalar(select(Observation))
        assert row.beacon_interval_raw is None
        assert row.raw_fields[10] == '9' * 100
