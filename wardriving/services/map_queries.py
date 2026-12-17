"""Viewport-filtered sightings, not inferred access-point positions."""
import math

from sqlalchemy import func, literal, or_, select

from ..models import MacAddress, Observation, ScanSession, SessionNetwork
from .queries import READY, get_session
from .storage import ImportProblem

MERCATOR_LIMIT = 85.0511287798066
MAX_FEATURES = 5000


def parse_bbox(value):
    try:
        parts = value.split(',')
        if len(parts) != 4:
            raise ValueError
        west, south, east, north = (float(part) for part in parts)
        if (not all(math.isfinite(v) for v in (west, south, east, north)) or
                not -180 <= west <= 180 or not -180 <= east <= 180 or
                not -90 <= south <= north <= 90):
            raise ValueError
        return west, south, east, north
    except (ValueError, AttributeError):
        raise ValueError('bbox must be finite west,south,east,north in geographic ranges') from None


def longitude_filter(west, east):
    longitude = Observation.longitude
    condition = (or_(longitude >= west, longitude <= east) if west > east
                 else longitude.between(west, east))
    # -180 and +180 represent the same seam; include both on either boundary.
    if west == -180 or east == -180:
        condition = or_(condition, longitude == 180)
    if west == 180 or east == 180:
        condition = or_(condition, longitude == -180)
    return condition


def sightings(db, *, bbox, mode='networks', session_id=None, mac_id=None,
              q='', start=None, end=None, limit=MAX_FEATURES):
    if mode not in ('networks', 'observations') or not 1 <= limit <= MAX_FEATURES:
        raise ValueError('Invalid map mode or feature limit')
    west, south, east, north = parse_bbox(bbox)
    if session_id is not None:
        get_session(db, session_id)
    if mac_id is not None and db.get(MacAddress, mac_id) is None:
        raise ImportProblem('not_found', 'MAC address not found')
    base = select(
        Observation.id.label('observation_id'), Observation.session_network_id.label('network_id'),
        Observation.latitude, Observation.longitude, Observation.observed_at,
        Observation.occurrence_count, Observation.signal_status, Observation.signal_unit,
        Observation.snr_raw, Observation.signal_raw, Observation.noise_raw, Observation.channel,
        SessionNetwork.session_id, SessionNetwork.mac_id, SessionNetwork.ssid,
        MacAddress.address.label('mac'), ScanSession.display_name.label('session_name')
    ).select_from(Observation).join(SessionNetwork).join(MacAddress).join(ScanSession).where(
        ScanSession.status.in_(READY), Observation.location_status == 'valid',
        Observation.latitude.between(south, north), longitude_filter(west, east))
    if session_id is not None:
        base = base.where(SessionNetwork.session_id == session_id)
    if mac_id is not None:
        base = base.where(SessionNetwork.mac_id == mac_id)
    if q:
        base = base.where(or_(SessionNetwork.ssid.icontains(q, autoescape=True),
                              MacAddress.address.icontains(q, autoescape=True)))
    if start is not None:
        base = base.where(Observation.observed_at >= start)
    if end is not None:
        base = base.where(Observation.observed_at < end)
    if mode == 'networks':
        ranked = base.add_columns(
            func.row_number().over(partition_by=Observation.session_network_id,
                order_by=(Observation.observed_at.asc().nulls_last(), Observation.id)).label('rank'),
            func.count().over(partition_by=Observation.session_network_id).label('matching_observation_count')
        ).subquery()
        candidates = select(ranked).where(ranked.c.rank == 1)
        count = db.scalar(select(func.count()).select_from(candidates.subquery()))
        rows = db.execute(candidates.order_by(ranked.c.network_id).limit(limit)).mappings()
    else:
        count = db.scalar(select(func.count()).select_from(base.subquery()))
        rows = db.execute(base.add_columns(literal(1).label('matching_observation_count'))
                          .order_by(Observation.id).limit(limit)).mappings()
    features = []
    for row in rows:
        properties = {key: value for key, value in row.items()
                      if key not in ('latitude', 'longitude', 'rank')}
        features.append(dict(type='Feature', id=row['observation_id'],
                             geometry=dict(type='Point', coordinates=[row['longitude'], row['latitude']]),
                             properties=properties))
    return dict(type='FeatureCollection', mode=mode, features=features, matched_count=count,
                returned_count=len(features), truncated=count > len(features), limit=limit)
