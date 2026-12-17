"""SQLite engine/session lifecycle. Importing this module opens no database."""
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import Session


def create_db_engine(url='sqlite+pysqlite:///wardriving.sqlite3', *, busy_timeout_ms=5000):
    url = make_url(url) if isinstance(url, str) else url
    if url.get_backend_name() != 'sqlite':
        raise ValueError('Only SQLite is supported in this milestone')
    if busy_timeout_ms < 0:
        raise ValueError('Busy timeout must be nonnegative')
    engine = create_engine(url, connect_args={'timeout': busy_timeout_ms / 1000})

    @event.listens_for(engine, 'connect')
    def configure(connection, record):
        cursor = connection.cursor()
        cursor.execute('PRAGMA foreign_keys=ON')
        cursor.execute(f'PRAGMA busy_timeout={int(busy_timeout_ms)}')
        cursor.execute('PRAGMA journal_mode=WAL')
        cursor.close()
    return engine


def sqlite_url(path):
    return URL.create('sqlite+pysqlite', database=str(path))


@contextmanager
def session_scope(engine):
    """Commit on success, roll back on failure, always close the session."""
    with Session(engine) as session:
        with session.begin():
            yield session
