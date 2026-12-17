"""Initialize, import and inspect a private local wardriving archive."""
import argparse
from datetime import date
import json
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.util.exc import CommandError
from sqlalchemy.exc import SQLAlchemyError
from .db import create_db_engine, sqlite_url
from .parsers.base import ParseOptions
from .services.imports import ImportOptions, ImportService
from .services.storage import ImportProblem

ROOT = Path(__file__).resolve().parents[1]


def migration_config():
    return Config(str(ROOT / 'alembic.ini'))


def upgrade_database(path):
    new_file = not Path(path).exists()
    engine = create_db_engine(sqlite_url(path))
    try:
        with engine.connect() as connection:
            config = migration_config()
            config.attributes['connection'] = connection
            command.upgrade(config, 'head')
        if new_file:
            os.chmod(path, 0o600)
    finally:
        engine.dispose()


def _print_result(result, as_json):
    if as_json:
        print(json.dumps(result.to_dict(), ensure_ascii=True))
        return
    counts = result.counts
    if result.error_summary:
        print(f'Import failure: {result.error_summary!r}')
    print(f'Session {result.session_id}: {result.status}' +
          (' (already imported)' if result.already_imported else ''))
    print(f"Networks: {counts['network_count']}; observations: {counts['observation_count']}; "
          f"exact repeats: {counts['duplicate_row_count']}; GPS: {result.gps_coverage}")
    print(f"Accepted rows: {counts['accepted_row_count']}; rejected: {counts['rejected_row_count']}; "
          f"warnings: {counts['warning_count']}; errors: {counts['error_count']}")
    for issue in result.issues[:20]:
        # repr prevents control sequences from uploaded/source text affecting the terminal.
        print(f"{issue['severity']} line {issue['line_number']} {issue['code']}: {issue['message']!r}")
    hidden = len(result.issues) - min(20, len(result.issues)) + counts['omitted_issue_count']
    if hidden:
        print(f'{hidden} issue details not shown; use inspect-session --json for retained details')


def main(argv=None):
    parser = argparse.ArgumentParser(description='Manage the local wardriving database')
    sub = parser.add_subparsers(dest='command', required=True)
    init = sub.add_parser('init-db', help='Create or upgrade a database without replacing it')
    init.add_argument('path', type=Path)
    ingest = sub.add_parser('import', help='Import one NetStumbler text session')
    ingest.add_argument('path', type=Path)
    ingest.add_argument('--format', dest='format_id')
    ingest.add_argument('--encoding', default='utf-8-sig')
    ingest.add_argument('--date', type=date.fromisoformat, dest='date_override')
    ingest.add_argument('--strict', action='store_true')
    ingest.add_argument('--retry-failed', action='store_true')
    ingest.add_argument('--max-bytes', type=int, default=25 * 1024 * 1024)
    ingest.add_argument('--max-issues', type=int, default=1000)
    inspect_cmd = sub.add_parser('inspect-session', help='Inspect import status, counts and retained issues')
    inspect_cmd.add_argument('session_id', type=int)
    recover = sub.add_parser('recover-imports', help='Mark interrupted processing sessions failed')
    cleanup = sub.add_parser('cleanup-storage', help='Remove generated temporary files and unreferenced originals')
    for cmd in (ingest, inspect_cmd, recover, cleanup):
        cmd.add_argument('--db', type=Path, default=Path('wardriving.sqlite3'))
        cmd.add_argument('--storage', type=Path,
                         help='Private source directory; default: <database filename>.sources beside DB')
        cmd.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    engine = None
    try:
        if args.command == 'init-db':
            upgrade_database(args.path)
            print(f'Database ready: {args.path}')
            return 0
        if not args.db.is_file():
            raise ImportProblem('database', 'Initialize the database with init-db first')
        engine = create_db_engine(sqlite_url(args.db))
        storage = args.storage or args.db.with_name(args.db.name + '.sources')
        service = ImportService(engine, storage)
        if args.command == 'import':
            result = service.import_path(args.path, ImportOptions(
                parser=ParseOptions(encoding=args.encoding, date_override=args.date_override),
                strict=args.strict, retry_failed=args.retry_failed, format_id=args.format_id,
                max_bytes=args.max_bytes, max_issues=args.max_issues))
            _print_result(result, args.json)
            return 0 if result.status in ('ready', 'ready_with_warnings') else 1
        if args.command == 'inspect-session':
            _print_result(service.result(args.session_id), args.json)
            return 0
        count = service.recover_interrupted() if args.command == 'recover-imports' else service.cleanup_storage()
        print(json.dumps({'count': count}) if args.json else f'{args.command}: {count}')
        return 0
    except (ImportProblem, OSError, ValueError, RuntimeError, CommandError, SQLAlchemyError) as exc:
        code = exc.code if isinstance(exc, ImportProblem) else 'configuration'
        message = str(exc)
        if isinstance(exc, SQLAlchemyError):
            code, message = 'database', 'Database operation failed; check initialization, permissions and active writers'
        payload = dict(error=code, message=message, session_id=getattr(exc, 'session_id', None))
        if getattr(args, 'json', False):
            print(json.dumps(payload, ensure_ascii=True))
        else:
            print(f'{code}: {message!r}')
        return 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == '__main__':
    raise SystemExit(main())
