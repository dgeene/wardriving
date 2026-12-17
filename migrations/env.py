"""Migration configuration; supports CLI URLs and injected test connections."""
from alembic import context
from wardriving.db import create_db_engine
from wardriving.models import Base

config = context.config


def run(connection):
    from sqlalchemy import inspect
    tables = set(inspect(connection).get_table_names())
    if tables and 'alembic_version' not in tables:
        raise RuntimeError('Unversioned database is not empty; use a fresh database path')
    # End the read-only schema inspection transaction before Alembic owns one.
    connection.commit()
    context.configure(connection=connection, target_metadata=Base.metadata,
                      render_as_batch=True, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(url=config.get_main_option('sqlalchemy.url'),
                      target_metadata=Base.metadata, literal_binds=True,
                      dialect_opts={'paramstyle': 'named'})
    with context.begin_transaction():
        context.run_migrations()
else:
    connection = config.attributes.get('connection')
    if connection is not None:
        run(connection)
    else:
        engine = create_db_engine(config.get_main_option('sqlalchemy.url'))
        try:
            with engine.connect() as connection:
                run(connection)
        finally:
            engine.dispose()
