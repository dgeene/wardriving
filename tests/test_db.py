from datetime import datetime, timedelta, timezone
import sqlite3

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import delete, func, inspect, select, text
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session

from wardriving.cli import migration_config, upgrade_database
from wardriving.db import create_db_engine, session_scope, sqlite_url
from wardriving.models import (Base, ImportIssue, MacAddress, Observation,
                              ScanSession, SessionNetwork)


@pytest.fixture(params=['memory', 'file'])
def engine(request, tmp_path):
    url = 'sqlite+pysqlite:///:memory:' if request.param == 'memory' else sqlite_url(tmp_path / 'test.db')
    engine = create_db_engine(url)
    with engine.connect() as connection:
        config = migration_config()
        config.attributes['connection'] = connection
        command.upgrade(config, 'head')
    yield engine
    engine.dispose()


def scan(digest='a' * 64, **changes):
    values = dict(display_name='Test', original_filename='test.txt',
                  source_sha256=digest, source_size_bytes=10,
                  format_id='netstumbler_text', parser_version='v1')
    values.update(changes)
    return ScanSession(**values)


def seed(db):
    capture = scan()
    mac = MacAddress(address='02:00:00:00:00:01')
    network = SessionNetwork(session=capture, mac=mac, ssid='')
    db.add(network)
    db.flush()
    return capture, mac, network


def sighting(network, **changes):
    values = dict(network=network, source_line_number=5,
                  record_fingerprint='b' * 64, raw_fields=['raw', '(  )'])
    values.update(changes)
    return Observation(**values)


def test_commit_reload_and_utc(engine):
    offset = timezone(timedelta(hours=5, minutes=30))
    start = datetime(2020, 1, 1, 10, tzinfo=offset)
    with session_scope(engine) as db:
        capture, _, network = seed(db)
        capture.header_date = start.date()
        capture.source_metadata = {'creator': 'test'}
        capture.observed_start_at = start
        capture.observed_end_at = start + timedelta(seconds=79)
        capture.observation_count = capture.located_observation_count = 1
        db.add(sighting(network, observed_at=start, latitude=10, longitude=-20,
                        location_status='valid', occurrence_count=2))
        db.add(ImportIssue(session=capture, severity='warning', code='example', message='safe text'))
        capture_id = capture.id
    with Session(engine) as db:
        capture = db.get(ScanSession, capture_id)
        assert capture.observed_start_at == start.astimezone(timezone.utc)
        assert capture.observed_start_at.tzinfo == timezone.utc
        assert capture.imported_at.tzinfo == timezone.utc
        assert capture.header_date == start.date()
        assert capture.source_metadata == {'creator': 'test'}
        assert capture.import_options == {}
        assert capture.duration_seconds == 79
        assert capture.gps_coverage == 'all'
        row = capture.networks[0].observations[0]
        assert row.observed_at.tzinfo == timezone.utc
        assert row.raw_fields == ['raw', '(  )']
        assert row.occurrence_count == 2
        assert row.longitude == -20


def test_mac_history_ssid_identity_and_cross_session_fingerprints(engine):
    with session_scope(engine) as db:
        first, mac, network = seed(db)
        second = scan('c' * 64)
        other = SessionNetwork(session=second, mac=mac, ssid='Renamed')
        db.add_all([other, SessionNetwork(session=first, mac=mac, ssid='Alpha'),
                    SessionNetwork(session=first, mac=mac, ssid='alpha')])
        db.add_all([sighting(network), sighting(other)])
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(MacAddress)) == 1
        assert db.scalar(select(func.count()).select_from(SessionNetwork)) == 4
        assert db.scalar(select(func.count()).select_from(Observation)) == 2


@pytest.mark.parametrize('kind', ['mac', 'session', 'network', 'fingerprint'])
def test_duplicate_constraints(engine, kind):
    with Session(engine) as db:
        capture, mac, network = seed(db)
        db.add(sighting(network))
        db.commit()
        duplicate = {
            'mac': lambda: MacAddress(address=mac.address),
            'session': lambda: scan(),
            'network': lambda: SessionNetwork(session=capture, mac=mac, ssid=''),
            'fingerprint': lambda: sighting(network),
        }[kind]()
        db.add(duplicate)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()
        assert db.scalar(select(func.count()).select_from(Observation)) == 1


@pytest.mark.parametrize('values', [
    {'latitude': 1},
    {'latitude': 1, 'longitude': 2, 'location_status': 'missing'},
    {'location_status': 'valid'},
    {'latitude': 91, 'longitude': 2, 'location_status': 'valid'},
    {'latitude': 1, 'longitude': -181, 'location_status': 'valid'},
    {'occurrence_count': 0}, {'source_line_number': 0},
    {'record_fingerprint': 'bad'}, {'signal_status': 'imaginary'},
])
def test_observation_constraints(engine, values):
    with Session(engine) as db:
        _, _, network = seed(db)
        db.add(sighting(network, **values))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()


@pytest.mark.parametrize('value', [float('nan'), float('inf'), -float('inf')])
def test_nonfinite_coordinates_rejected(engine, value):
    with Session(engine) as db:
        _, _, network = seed(db)
        db.add(sighting(network, latitude=value, longitude=1, location_status='valid'))
        with pytest.raises(StatementError, match='finite'):
            db.flush()
        db.rollback()


def test_naive_datetime_rejected(engine):
    with Session(engine) as db:
        db.add(scan(imported_at=datetime(2020, 1, 1)))
        with pytest.raises(StatementError, match='timezone-aware'):
            db.flush()
        db.rollback()


@pytest.mark.parametrize('values', [
    {'status': 'invalid'}, {'source_row_count': -1},
    {'source_size_bytes': -1}, {'source_sha256': 'g' * 64},
])
def test_session_constraints(engine, values):
    with Session(engine) as db:
        db.add(scan(**values))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()


@pytest.mark.parametrize('address', ['BAD', 'AA:00:00:00:00:00', '02:00:00:00:00:zz'])
def test_canonical_mac_constraint(engine, address):
    with Session(engine) as db:
        db.add(MacAddress(address=address))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()


def test_foreign_keys_restrict_and_cascade(engine):
    with session_scope(engine) as db:
        capture, mac, network = seed(db)
        second = scan('d' * 64)
        db.add(SessionNetwork(session=second, mac=mac, ssid='Elsewhere'))
        db.add(sighting(network))
        db.add(ImportIssue(session=capture, severity='error', code='test', message='example'))
        first_id, mac_id = capture.id, mac.id
    with Session(engine) as db:
        with pytest.raises(IntegrityError):
            db.execute(delete(MacAddress).where(MacAddress.id == mac_id))
        db.rollback()
    with session_scope(engine) as db:
        # SQL deletion checks database cascades, not merely ORM cascades.
        db.execute(delete(ScanSession).where(ScanSession.id == first_id))
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Observation)) == 0
        assert db.scalar(select(func.count()).select_from(ImportIssue)) == 0
        assert db.scalar(select(func.count()).select_from(SessionNetwork)) == 1
        assert db.get(MacAddress, mac_id) is not None
        db.add(SessionNetwork(session_id=999, mac_id=mac_id, ssid='Invalid FK'))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()


def test_session_scope_rolls_back(engine):
    with pytest.raises(RuntimeError):
        with session_scope(engine) as db:
            seed(db)
            raise RuntimeError('abort')
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(ScanSession)) == 0
        assert db.scalar(select(func.count()).select_from(MacAddress)) == 0


def test_pragmas_every_connection_and_schema_matches_models(engine):
    for _ in range(2):
        with engine.connect() as connection:
            assert connection.scalar(text('PRAGMA foreign_keys')) == 1
            assert connection.scalar(text('PRAGMA busy_timeout')) == 5000
            assert connection.scalar(text('PRAGMA journal_mode')) in ('wal', 'memory')
            assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
        engine.dispose()
        # Disposing an in-memory engine deletes its DB; only connection settings
        # are checked on the second connection in that case.
        if engine.url.database == ':memory:':
            break


def schema_signature(connection):
    inspector = inspect(connection)
    result = {}
    for table in inspector.get_table_names():
        result[table] = {
            'columns': [(c['name'], str(c['type']), c['nullable'], c['default'])
                        for c in inspector.get_columns(table)],
            'checks': sorted(c['sqltext'] for c in inspector.get_check_constraints(table)),
            'unique': sorted(tuple(c['column_names']) for c in inspector.get_unique_constraints(table)),
            'foreign_keys': sorted((tuple(c['constrained_columns']), c['referred_table'],
                                    c['options'].get('ondelete')) for c in inspector.get_foreign_keys(table)),
            'indexes': sorted((i['name'], tuple(i['column_names']), i['unique'],
                               str(i.get('dialect_options', {}).get('sqlite_where', '')))
                              for i in inspector.get_indexes(table)),
        }
    return result


@pytest.mark.parametrize('values', [
    {'severity': 'info'}, {'line_number': 0}, {'source_excerpt': 'x' * 501},
])
def test_issue_constraints(engine, values):
    with Session(engine) as db:
        capture, _, _ = seed(db)
        fields = dict(session=capture, severity='warning', code='example', message='text')
        fields.update(values)
        db.add(ImportIssue(**fields))
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()


def test_derived_duration_and_coverage():
    capture = scan(observation_count=2, located_observation_count=0)
    assert capture.duration_seconds is None
    assert capture.gps_coverage == 'none'
    capture.located_observation_count = 1
    assert capture.gps_coverage == 'partial'
    capture.located_observation_count = 2
    assert capture.gps_coverage == 'all'


def test_sql_snapshot_matches_migration(tmp_path):
    from pathlib import Path
    migrated = tmp_path / 'migrated.db'
    snapshot = tmp_path / 'snapshot.db'
    upgrade_database(migrated)
    with sqlite3.connect(snapshot) as db:
        db.executescript((Path(__file__).resolve().parents[1] / 'create_database.sql').read_text())
        assert db.execute('SELECT version_num FROM alembic_version').fetchone() == ('0001',)
    first = create_db_engine(sqlite_url(migrated))
    second = create_db_engine(sqlite_url(snapshot))
    try:
        with first.connect() as a, second.connect() as b:
            assert schema_signature(a) == schema_signature(b)
    finally:
        first.dispose()
        second.dispose()
    # A snapshot-created DB is already versioned; upgrade is harmless.
    upgrade_database(snapshot)


def test_init_is_idempotent_and_preserves_data(tmp_path):
    path = tmp_path / 'fresh.db'
    upgrade_database(path)
    engine = create_db_engine(sqlite_url(path))
    with session_scope(engine) as db:
        seed(db)
    engine.dispose()
    upgrade_database(path)
    engine = create_db_engine(sqlite_url(path))
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(ScanSession)) == 1
    engine.dispose()


def test_migration_downgrade_upgrade_on_disposable_database(tmp_path):
    engine = create_db_engine(sqlite_url(tmp_path / 'disposable.db'))
    try:
        with engine.connect() as connection:
            config = migration_config()
            config.attributes['connection'] = connection
            command.upgrade(config, 'head')
            command.downgrade(config, 'base')
            assert set(inspect(connection).get_table_names()) == {'alembic_version'}
            connection.commit()
            command.upgrade(config, 'head')
            assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
    finally:
        engine.dispose()


def test_init_refuses_unversioned_database(tmp_path):
    path = tmp_path / 'unrelated.db'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE unrelated (value TEXT)')
        db.execute("INSERT INTO unrelated VALUES ('keep')")
    with pytest.raises(RuntimeError, match='not empty'):
        upgrade_database(path)
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT value FROM unrelated').fetchone() == ('keep',)
        assert db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [('unrelated',)]
