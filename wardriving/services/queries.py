"""Shared bounded read queries. Only ready sessions expose scan contents."""
from sqlalchemy import Integer, func, or_, select

from ..models import ImportIssue, MacAddress, Observation, ScanSession, SessionNetwork
from .storage import ImportProblem

READY = ('ready', 'ready_with_warnings')
COUNT_FIELDS = ('source_row_count', 'accepted_row_count', 'rejected_row_count',
                'network_count', 'observation_count', 'duplicate_row_count',
                'located_observation_count', 'warning_count', 'error_count', 'omitted_issue_count')


def page_result(items, total, page, limit, **extra):
    return dict(items=items, total=total, page=page, limit=limit, **extra)


def get_session(db, session_id):
    capture = db.get(ScanSession, session_id)
    if capture is None:
        raise ImportProblem('not_found', 'Scan session not found')
    return capture


def session_summary(capture):
    return {**{field: getattr(capture, field) for field in (
        'id', 'display_name', 'original_filename', 'format_id', 'format_variant',
        'source_creator', 'status', 'imported_at', 'observed_start_at',
        'observed_end_at', 'duration_seconds', 'gps_coverage', 'error_summary')},
        'counts': {field: getattr(capture, field) for field in COUNT_FIELDS}}


def sessions(db, *, page=1, limit=50, q='', status='completed', start=None, end=None):
    statement = select(ScanSession)
    if status == 'completed':
        statement = statement.where(ScanSession.status.in_(READY))
    elif status != 'all':
        statement = statement.where(ScanSession.status == status)
    if q:
        statement = statement.where(or_(ScanSession.display_name.icontains(q, autoescape=True),
                                       ScanSession.original_filename.icontains(q, autoescape=True)))
    if start:
        statement = statement.where(ScanSession.observed_start_at >= start)
    if end:
        statement = statement.where(ScanSession.observed_start_at < end)
    total = db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = db.scalars(statement.order_by(ScanSession.imported_at.desc(), ScanSession.id.desc())
                     .offset((page - 1) * limit).limit(limit))
    return page_result([session_summary(row) for row in rows], total, page, limit)


def session_detail(db, session_id):
    capture = get_session(db, session_id)
    bounds = None
    if capture.status in READY:
        south, north, west, east = db.execute(select(
            func.min(Observation.latitude), func.max(Observation.latitude),
            func.min(Observation.longitude), func.max(Observation.longitude))
            .join(SessionNetwork).where(SessionNetwork.session_id == session_id,
                                        Observation.location_status == 'valid')).one()
        if south is not None:
            bounds = dict(south=south, north=north, west=west, east=east)
    return {**session_summary(capture), **{field: getattr(capture, field) for field in (
        'header_date', 'parser_version', 'source_size_bytes', 'completed_at',
        'import_options', 'source_metadata')}, 'bounds': bounds}


def issues(db, session_id, *, page=1, limit=50):
    capture = get_session(db, session_id)
    statement = select(ImportIssue).where(ImportIssue.session_id == session_id)
    total = db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = db.scalars(statement.order_by(ImportIssue.id).offset((page - 1) * limit).limit(limit))
    return page_result([{field: getattr(row, field) for field in
                         ('severity', 'code', 'line_number', 'message')} for row in rows],
                       total, page, limit, omitted_issue_count=capture.omitted_issue_count)


def _network_select():
    return select(SessionNetwork.id).join(MacAddress).join(ScanSession).where(ScanSession.status.in_(READY))


def _summaries(db, statement, page, limit):
    total = db.scalar(select(func.count()).select_from(statement.subquery()))
    page_ids = statement.order_by(SessionNetwork.id).offset((page - 1) * limit).limit(limit).subquery()
    aggregates = select(
        Observation.session_network_id.label('network_id'),
        func.min(Observation.observed_at).label('first_seen_at'),
        func.max(Observation.observed_at).label('last_seen_at'),
        func.count().label('observation_count'),
        func.sum((Observation.location_status == 'valid').cast(Integer)).label('located_observation_count')
    ).where(Observation.session_network_id.in_(select(page_ids.c.id))).group_by(Observation.session_network_id).subquery()
    rows = db.execute(select(
        SessionNetwork.id, SessionNetwork.session_id, SessionNetwork.mac_id, SessionNetwork.ssid,
        ScanSession.display_name.label('session_name'), MacAddress.address.label('mac'),
        aggregates.c.first_seen_at, aggregates.c.last_seen_at,
        func.coalesce(aggregates.c.observation_count, 0).label('observation_count'),
        func.coalesce(aggregates.c.located_observation_count, 0).label('located_observation_count'))
        .join(MacAddress).join(ScanSession)
        .outerjoin(aggregates, aggregates.c.network_id == SessionNetwork.id)
        .where(SessionNetwork.id.in_(select(page_ids.c.id))).order_by(SessionNetwork.id)).mappings().all()
    items = [dict(row, channels=[], channels_truncated=False) for row in rows]
    if items:
        # At most 33 distinct channels per page item; avoid unbounded GROUP_CONCAT.
        distinct_channels = select(Observation.session_network_id.label('network_id'), Observation.channel).where(
            Observation.session_network_id.in_([row['id'] for row in items]),
            Observation.channel.is_not(None)).distinct().subquery()
        ranked = select(distinct_channels, func.row_number().over(
            partition_by=distinct_channels.c.network_id,
            order_by=distinct_channels.c.channel).label('rank')).subquery()
        by_id = {row['id']: row for row in items}
        for network_id, channel, rank in db.execute(select(ranked).where(ranked.c.rank <= 33)):
            if rank <= 32:
                by_id[network_id]['channels'].append(channel)
            else:
                by_id[network_id]['channels_truncated'] = True
        for item in items:
            item['channels'].sort()
    return page_result(items, total, page, limit)


def networks(db, session_id, *, page=1, limit=50, q=''):
    get_session(db, session_id)
    statement = _network_select().where(SessionNetwork.session_id == session_id)
    if q:
        statement = statement.where(or_(SessionNetwork.ssid.icontains(q, autoescape=True),
                                       MacAddress.address.icontains(q, autoescape=True)))
    return _summaries(db, statement, page, limit)


def observations(db, network_id, *, page=1, limit=50):
    summary = _summaries(db, _network_select().where(SessionNetwork.id == network_id), 1, 1)
    if not summary['items']:
        raise ImportProblem('not_found', 'Network not found')
    statement = select(Observation).where(Observation.session_network_id == network_id)
    total = db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = db.scalars(statement.order_by(Observation.observed_at.asc().nulls_last(), Observation.id)
                     .offset((page - 1) * limit).limit(limit))
    fields = ('id', 'observed_at', 'source_line_number', 'occurrence_count', 'latitude',
              'longitude', 'location_status', 'network_type', 'snr_raw', 'signal_raw',
              'noise_raw', 'signal_status', 'signal_unit', 'channel', 'source_name',
              'flags_raw', 'channel_bits_raw', 'beacon_interval_raw', 'data_rate_raw')
    return page_result([{field: getattr(row, field) for field in fields} for row in rows],
                       total, page, limit, network=summary['items'][0])


def mac_history(db, mac_id, *, page=1, limit=50):
    mac = db.get(MacAddress, mac_id)
    if mac is None:
        raise ImportProblem('not_found', 'MAC address not found')
    return {**_summaries(db, _network_select().where(SessionNetwork.mac_id == mac_id), page, limit),
            'id': mac.id, 'address': mac.address}
