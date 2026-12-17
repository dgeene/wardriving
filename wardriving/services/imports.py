"""Transactional, idempotent scan import shared by CLI and future HTTP routes."""
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO

from sqlalchemy import Integer, bindparam, delete, func, select, tuple_
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..models import ImportIssue, MacAddress, Observation, ScanSession, SessionNetwork
from ..parsers import netstumbler_text
from ..parsers.base import (ParseIssue, ParseOptions, ParsedObservation,
                            SessionMetadata, fingerprint_input)
from ..parsers.registry import PROBE_BYTES, detect
from .storage import ImportProblem, SourceStorage, importer_lock


@dataclass(frozen=True)
class ImportOptions:
    parser: ParseOptions = field(default_factory=ParseOptions)
    strict: bool = False
    retry_failed: bool = False
    format_id: str | None = None
    max_bytes: int = 25 * 1024 * 1024
    max_issues: int = 1000
    batch_size: int = 200

    def __post_init__(self):
        if self.max_bytes < 1 or self.max_issues < 0 or not 1 <= self.batch_size <= 200:
            raise ValueError('Invalid import limits (batch size must be 1..200)')


@dataclass(frozen=True)
class ImportResult:
    session_id: int
    status: str
    already_imported: bool
    counts: dict
    issues: list[dict]
    duration_seconds: float | None
    gps_coverage: str
    error_summary: str | None

    def to_dict(self):
        return asdict(self)


class _Abort(Exception):
    pass


class _Diagnostics:
    def __init__(self, limit):
        self.limit = limit
        self.details = []
        self.warnings = self.errors = self.omitted = 0
        self.rejected = self.accepted = 0

    def add(self, issue):
        if issue.severity == 'warning':
            self.warnings += 1
        else:
            self.errors += 1
        if len(self.details) < self.limit:
            self.details.append(issue)
        else:
            self.omitted += 1

    def persist(self, db, capture):
        capture.warning_count = self.warnings
        capture.error_count = self.errors
        capture.omitted_issue_count = self.omitted
        capture.accepted_row_count = self.accepted
        capture.rejected_row_count = self.rejected
        capture.source_row_count = self.accepted + self.rejected
        if self.details:
            db.execute(insert(ImportIssue), [dict(
                session_id=capture.id, line_number=i.line_number, severity=i.severity,
                code=i.code, message=i.message[:1000]) for i in self.details])


def _safe_name(filename):
    # Handle both platform path separators, including browser-supplied names.
    name = str(filename).replace('\\', '/').rsplit('/', 1)[-1]
    return ''.join(c for c in name if c.isprintable())[:255] or 'scan'


def _flush_batch(db, session_id, batch):
    """Bounded queries/executemany, never a SELECT or commit per source row."""
    addresses = sorted({r.mac for r in batch})
    db.execute(insert(MacAddress).on_conflict_do_nothing(index_elements=['address']),
               [{'address': address} for address in addresses])
    macs = dict(db.execute(select(MacAddress.address, MacAddress.id)
                           .where(MacAddress.address.in_(addresses))).all())
    pairs = {(macs[r.mac], r.ssid) for r in batch}
    db.execute(insert(SessionNetwork).on_conflict_do_nothing(
        index_elements=['session_id', 'mac_id', 'ssid']),
        [dict(session_id=session_id, mac_id=mac_id, ssid=ssid) for mac_id, ssid in pairs])
    networks = {(mac_id, ssid): id_ for id_, mac_id, ssid in db.execute(
        select(SessionNetwork.id, SessionNetwork.mac_id, SessionNetwork.ssid).where(
            SessionNetwork.session_id == session_id,
            tuple_(SessionNetwork.mac_id, SessionNetwork.ssid).in_(pairs)))}
    unique = {}
    for row in batch:
        key = (networks[(macs[row.mac], row.ssid)], row.record_fingerprint)
        if key in unique:
            first, count = unique[key]
            if first.fingerprint_input != row.fingerprint_input:
                raise ImportProblem('fingerprint_collision', 'Record fingerprint collision')
            unique[key] = (first, count + 1)
        else:
            unique[key] = (row, 1)
    existing = {(r.session_network_id, r.record_fingerprint): r for r in db.execute(
        select(Observation.id, Observation.session_network_id, Observation.record_fingerprint,
               Observation.raw_fields, Observation.observed_at, Observation.occurrence_count)
        .where(Observation.session_network_id.in_({k[0] for k in unique}),
               Observation.record_fingerprint.in_({k[1] for k in unique})))}
    additions, increments = [], []
    for key, (row, count) in unique.items():
        if key in existing:
            stored = existing[key]
            if stored.observed_at is None or fingerprint_input(stored.raw_fields, stored.observed_at) != row.fingerprint_input:
                raise ImportProblem('fingerprint_collision', 'Record fingerprint collision')
            increments.append({'_id': stored.id, '_count': stored.occurrence_count + count})
        else:
            values = asdict(row)
            values.pop('mac')
            values.pop('ssid')
            values['raw_fields'] = list(row.raw_fields)
            values.update(session_network_id=key[0], record_fingerprint=key[1], occurrence_count=count)
            additions.append(values)
    if additions:
        db.execute(insert(Observation).execution_options(render_nulls=True), additions)
    if increments:
        db.connection().execute(Observation.__table__.update().where(
            Observation.id == bindparam('_id')).values(occurrence_count=bindparam('_count')), increments)


class ImportService:
    def __init__(self, engine, storage_root):
        self.engine = engine
        self.storage = SourceStorage(storage_root)

    def result(self, session_id, already_imported=False):
        with Session(self.engine) as db:
            capture = db.get(ScanSession, session_id)
            if capture is None:
                raise ImportProblem('not_found', 'Scan session not found')
            issues = db.scalars(select(ImportIssue).where(ImportIssue.session_id == session_id)
                                .order_by(ImportIssue.id)).all()
            counts = {name: getattr(capture, name) for name in (
                'source_row_count', 'accepted_row_count', 'rejected_row_count', 'network_count',
                'observation_count', 'duplicate_row_count', 'located_observation_count',
                'warning_count', 'error_count', 'omitted_issue_count')}
            return ImportResult(session_id, capture.status, already_imported, counts,
                                [dict(severity=i.severity, code=i.code, line_number=i.line_number,
                                      message=i.message) for i in issues],
                                capture.duration_seconds, capture.gps_coverage, capture.error_summary)

    def _recover(self):
        # Safe only with the cross-process importer lock: no live importer can own these.
        with Session(self.engine) as db, db.begin():
            captures = db.scalars(select(ScanSession).where(ScanSession.status == 'processing')).all()
            for capture in captures:
                capture.status = 'failed'
                capture.completed_at = datetime.now(timezone.utc)
                capture.error_summary = 'interrupted_import'
                capture.error_count += 1
                retained = db.scalar(select(func.count()).select_from(ImportIssue)
                                     .where(ImportIssue.session_id == capture.id))
                if retained < capture.import_options.get('max_issues', 1000):
                    db.add(ImportIssue(session_id=capture.id, severity='error',
                        code='interrupted_import', message='Import interrupted; explicit retry required'))
                else:
                    capture.omitted_issue_count += 1
            return len(captures)

    def recover_interrupted(self):
        with importer_lock(self.engine):
            return self._recover()

    def cleanup_storage(self):
        with importer_lock(self.engine):
            self._recover()
            with Session(self.engine) as db:
                keys = set(db.scalars(select(ScanSession.source_storage_key)
                                      .where(ScanSession.source_storage_key.is_not(None))))
            return self.storage.cleanup(keys)

    def import_path(self, path, options=None):
        try:
            with open(path, 'rb') as stream:
                return self.import_stream(stream, Path(path).name, options)
        except OSError as exc:
            raise ImportProblem('read_error', 'Cannot read source or private storage') from exc

    def import_stream(self, stream: BinaryIO, filename, options=None):
        options = options or ImportOptions()
        try:
            with importer_lock(self.engine):
                self._recover()
                with self.storage.stage(stream, options.max_bytes) as (path, digest, size):
                    with path.open('rb') as source:
                        probe = detect(source.read(PROBE_BYTES))
                    if not probe.supported or options.format_id not in (None, probe.adapter_id):
                        raise ImportProblem('unsupported_format', 'Unsupported scan format; export NetStumbler text')
                    with Session(self.engine) as db:
                        existing = db.scalar(select(ScanSession).where(ScanSession.source_sha256 == digest))
                        if existing is not None:
                            id_, status = existing.id, existing.status
                            if status in ('ready', 'ready_with_warnings'):
                                return self.result(id_, True)
                            if status != 'failed' or not options.retry_failed:
                                raise ImportProblem('retry_required', 'Failed import requires explicit retry', id_)
                        else:
                            id_ = None
                    key = self.storage.retain(path, digest)
                    parser_options = asdict(options.parser)
                    if parser_options['date_override'] is not None:
                        parser_options['date_override'] = parser_options['date_override'].isoformat()
                    with Session(self.engine) as db, db.begin():
                        if id_ is None:
                            capture = ScanSession(display_name=_safe_name(filename),
                                original_filename=_safe_name(filename), source_sha256=digest,
                                source_size_bytes=size, format_id=probe.adapter_id,
                                parser_version='netstumbler-text-v1')
                            db.add(capture)
                        else:
                            capture = db.get(ScanSession, id_)
                            db.execute(delete(ImportIssue).where(ImportIssue.session_id == id_))
                        capture.source_storage_key = key
                        capture.format_variant = probe.variant
                        capture.import_options = dict(parser_options, strict=options.strict,
                            max_bytes=options.max_bytes, max_issues=options.max_issues)
                        capture.status = 'processing'
                        capture.completed_at = None
                        capture.error_summary = None
                        for counter in ('source_row_count', 'accepted_row_count', 'rejected_row_count',
                                        'observation_count', 'duplicate_row_count', 'network_count',
                                        'located_observation_count', 'warning_count', 'error_count',
                                        'omitted_issue_count'):
                            setattr(capture, counter, 0)
                        capture.observed_start_at = capture.observed_end_at = None
                        capture.header_date = None
                        capture.source_creator = None
                        capture.source_metadata = {}
                        capture.imported_at = datetime.now(timezone.utc)
                        db.flush()
                        id_ = capture.id
                    self._ingest(path, id_, options)
                    return self.result(id_)
        except OperationalError as exc:
            raise ImportProblem('database_busy', 'Database is unavailable or busy; retry later') from exc
        except OSError as exc:
            raise ImportProblem('storage', 'Cannot read source or private storage') from exc

    def _ingest(self, path, id_, options):
        diagnostics = _Diagnostics(options.max_issues)
        batch = []
        failure = None
        try:
            with Session(self.engine) as db, db.begin():
                capture = db.get(ScanSession, id_)
                first_date = True
                with path.open('rb') as source:
                    for event in netstumbler_text.parse(source, options.parser):
                        if isinstance(event, SessionMetadata):
                            capture.source_creator = event.creator
                            capture.parser_version = event.parser_version
                            capture.source_metadata = dict(creator=event.creator, variant=event.variant,
                                                           encoding=event.encoding)
                            if first_date and event.date is not None:
                                capture.header_date = event.date
                                first_date = False
                        elif isinstance(event, ParseIssue):
                            diagnostics.add(event)
                            if event.severity == 'error' and not event.fatal:
                                diagnostics.rejected += 1
                            if event.fatal or (options.strict and event.severity == 'error'):
                                failure = event.code
                                raise _Abort
                        elif isinstance(event, ParsedObservation):
                            diagnostics.accepted += 1
                            batch.append(event)
                            if len(batch) >= options.batch_size:
                                _flush_batch(db, id_, batch)
                                batch.clear()
                if batch:
                    _flush_batch(db, id_, batch)
                if not diagnostics.accepted:
                    failure = 'no_records'
                    raise _Abort
                total, occurrences, located, start, end = db.execute(select(
                    func.count(Observation.id), func.coalesce(func.sum(Observation.occurrence_count), 0),
                    func.coalesce(func.sum((Observation.location_status == 'valid').cast(Integer)), 0),
                    func.min(Observation.observed_at), func.max(Observation.observed_at))
                    .join(SessionNetwork).where(SessionNetwork.session_id == id_)).one()
                capture.observation_count = total
                capture.duplicate_row_count = occurrences - total
                capture.located_observation_count = located
                capture.network_count = db.scalar(select(func.count()).select_from(SessionNetwork)
                                                  .where(SessionNetwork.session_id == id_))
                capture.observed_start_at, capture.observed_end_at = start, end
                if occurrences != diagnostics.accepted:
                    raise ImportProblem('invariant', 'Observation count invariant failed')
                diagnostics.persist(db, capture)
                capture.status = 'ready_with_warnings' if diagnostics.warnings or diagnostics.errors else 'ready'
                capture.completed_at = datetime.now(timezone.utc)
        except _Abort:
            pass
        except Exception as exc:
            failure = exc.code if isinstance(exc, ImportProblem) else 'persistence_error'
            diagnostics.add(ParseIssue('error', failure, None, 'Import failed; no observation data was published', True))
        else:
            return
        # Reservation survives; all newly inserted data/MACs above were rolled back.
        with Session(self.engine) as db, db.begin():
            capture = db.get(ScanSession, id_)
            diagnostics.persist(db, capture)
            capture.status = 'failed'
            capture.error_summary = failure or 'import_failed'
            capture.completed_at = datetime.now(timezone.utc)
