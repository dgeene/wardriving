"""Persistence model. Alembic migrations, not create_all(), manage user databases."""
from datetime import date, datetime, timezone
import math

from sqlalchemy import (CheckConstraint, Date, DateTime, Float, ForeignKey, Index,
                        Integer, JSON, MetaData, String, Text, UniqueConstraint, text)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


class UTCDateTime(TypeDecorator):
    """SQLite stores naive UTC; Python always reads aware UTC. Reject naive input."""
    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError('Datetime must be timezone-aware')
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=timezone.utc) if value is not None else None


class FiniteFloat(TypeDecorator):
    impl = Float
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None and not math.isfinite(value):
            raise ValueError('Coordinates must be finite')
        return value


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention={
        'ix': 'ix_%(table_name)s_%(column_0_name)s',
        'uq': 'uq_%(table_name)s_%(column_0_name)s',
        'ck': 'ck_%(table_name)s_%(constraint_name)s',
        'fk': 'fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s',
        'pk': 'pk_%(table_name)s',
    })


class ScanSession(Base):
    __tablename__ = 'scan_session'
    id: Mapped[int] = mapped_column(primary_key=True)
    display_name: Mapped[str] = mapped_column(Text)
    original_filename: Mapped[str] = mapped_column(Text)
    source_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    source_size_bytes: Mapped[int] = mapped_column(Integer)
    source_storage_key: Mapped[str | None] = mapped_column(Text)
    format_id: Mapped[str] = mapped_column(Text)
    format_variant: Mapped[str | None] = mapped_column(Text)
    source_creator: Mapped[str | None] = mapped_column(Text)
    parser_version: Mapped[str] = mapped_column(Text)
    import_options: Mapped[dict] = mapped_column(JSON, default=dict, server_default=text("'{}'"))
    header_date: Mapped[date | None] = mapped_column(Date)
    source_metadata: Mapped[dict] = mapped_column('metadata', JSON, default=dict, server_default=text("'{}'"))
    status: Mapped[str] = mapped_column(Text, default='processing', server_default='processing')
    imported_at: Mapped[datetime] = mapped_column(UTCDateTime, default=lambda: datetime.now(timezone.utc))
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    observed_start_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    observed_end_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    source_row_count: Mapped[int] = mapped_column(default=0, server_default='0')
    accepted_row_count: Mapped[int] = mapped_column(default=0, server_default='0')
    rejected_row_count: Mapped[int] = mapped_column(default=0, server_default='0')
    observation_count: Mapped[int] = mapped_column(default=0, server_default='0')
    duplicate_row_count: Mapped[int] = mapped_column(default=0, server_default='0')
    network_count: Mapped[int] = mapped_column(default=0, server_default='0')
    located_observation_count: Mapped[int] = mapped_column(default=0, server_default='0')
    warning_count: Mapped[int] = mapped_column(default=0, server_default='0')
    error_count: Mapped[int] = mapped_column(default=0, server_default='0')
    omitted_issue_count: Mapped[int] = mapped_column(default=0, server_default='0')
    error_summary: Mapped[str | None] = mapped_column(Text)
    networks: Mapped[list['SessionNetwork']] = relationship(back_populates='session', cascade='all, delete-orphan', passive_deletes=True)
    issues: Mapped[list['ImportIssue']] = relationship(back_populates='session', cascade='all, delete-orphan', passive_deletes=True)
    __table_args__ = (
        CheckConstraint("status IN ('processing','ready','ready_with_warnings','failed')", name='status'),
        CheckConstraint("length(source_sha256) = 64 AND source_sha256 NOT GLOB '*[^0-9a-f]*'", name='source_hash'),
        *(CheckConstraint(f'{field} >= 0', name=field) for field in (
            'source_size_bytes', 'source_row_count', 'accepted_row_count', 'rejected_row_count',
            'observation_count', 'duplicate_row_count', 'network_count', 'located_observation_count',
            'warning_count', 'error_count', 'omitted_issue_count')),
        CheckConstraint('(observed_start_at IS NULL AND observed_end_at IS NULL) OR '
                        '(observed_start_at IS NOT NULL AND observed_end_at IS NOT NULL AND observed_end_at >= observed_start_at)', name='time_bounds'),
        Index('ix_scan_session_status_start', 'status', 'observed_start_at'),
    )

    @property
    def duration_seconds(self):
        if self.observed_start_at is None or self.observed_end_at is None:
            return None
        return (self.observed_end_at - self.observed_start_at).total_seconds()

    @property
    def gps_coverage(self):
        if not self.located_observation_count:
            return 'none'
        return 'all' if self.located_observation_count == self.observation_count else 'partial'


class MacAddress(Base):
    __tablename__ = 'mac_address'
    id: Mapped[int] = mapped_column(primary_key=True)
    address: Mapped[str] = mapped_column(String(17), unique=True)
    networks: Mapped[list['SessionNetwork']] = relationship(back_populates='mac', passive_deletes='all')
    __table_args__ = (CheckConstraint(
        "length(address) = 17 AND address = lower(address) AND "
        "address GLOB '[0-9a-f][0-9a-f]:[0-9a-f][0-9a-f]:[0-9a-f][0-9a-f]:[0-9a-f][0-9a-f]:[0-9a-f][0-9a-f]:[0-9a-f][0-9a-f]'",
        name='canonical_address'),)


class SessionNetwork(Base):
    __tablename__ = 'session_network'
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey('scan_session.id', ondelete='CASCADE'))
    mac_id: Mapped[int] = mapped_column(ForeignKey('mac_address.id', ondelete='RESTRICT'))
    ssid: Mapped[str] = mapped_column(Text(collation='BINARY'))
    session: Mapped[ScanSession] = relationship(back_populates='networks')
    mac: Mapped[MacAddress] = relationship(back_populates='networks')
    observations: Mapped[list['Observation']] = relationship(back_populates='network', cascade='all, delete-orphan', passive_deletes=True)
    __table_args__ = (
        UniqueConstraint('session_id', 'mac_id', 'ssid', name='uq_session_network_identity'),
        Index('ix_session_network_mac_session', 'mac_id', 'session_id'),
        Index('ix_session_network_ssid', 'ssid'),
    )


class Observation(Base):
    __tablename__ = 'observation'
    id: Mapped[int] = mapped_column(primary_key=True)
    session_network_id: Mapped[int] = mapped_column(ForeignKey('session_network.id', ondelete='CASCADE'))
    observed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    source_line_number: Mapped[int] = mapped_column(Integer)
    record_fingerprint: Mapped[str] = mapped_column(String(64))
    occurrence_count: Mapped[int] = mapped_column(default=1, server_default='1')
    latitude: Mapped[float | None] = mapped_column(FiniteFloat)
    longitude: Mapped[float | None] = mapped_column(FiniteFloat)
    location_status: Mapped[str] = mapped_column(Text, default='missing', server_default='missing')
    network_type: Mapped[str | None] = mapped_column(Text)
    snr_raw: Mapped[int | None] = mapped_column(Integer)
    signal_raw: Mapped[int | None] = mapped_column(Integer)
    noise_raw: Mapped[int | None] = mapped_column(Integer)
    signal_status: Mapped[str] = mapped_column(Text, default='unknown', server_default='unknown')
    signal_unit: Mapped[str] = mapped_column(Text, default='netstumbler_raw', server_default='netstumbler_raw')
    source_name: Mapped[str | None] = mapped_column(Text)
    flags_raw: Mapped[str | None] = mapped_column(Text)
    channel_bits_raw: Mapped[str | None] = mapped_column(Text)
    beacon_interval_raw: Mapped[int | None] = mapped_column(Integer)
    data_rate_raw: Mapped[int | None] = mapped_column(Integer)
    channel: Mapped[int | None] = mapped_column(Integer)
    raw_fields: Mapped[list] = mapped_column(JSON)
    network: Mapped[SessionNetwork] = relationship(back_populates='observations')
    __table_args__ = (
        UniqueConstraint('session_network_id', 'record_fingerprint', name='uq_observation_fingerprint'),
        CheckConstraint('source_line_number > 0', name='source_line'),
        CheckConstraint('occurrence_count > 0', name='occurrences'),
        CheckConstraint("length(record_fingerprint) = 64 AND record_fingerprint NOT GLOB '*[^0-9a-f]*'", name='fingerprint'),
        CheckConstraint("location_status IN ('valid','missing','invalid')", name='location_status'),
        CheckConstraint("signal_status IN ('reported','unavailable','unknown')", name='signal_status'),
        CheckConstraint('(latitude IS NULL AND longitude IS NULL AND location_status != \'valid\') OR '
                        '(latitude IS NOT NULL AND longitude IS NOT NULL AND location_status = \'valid\' '
                        'AND latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180)', name='coordinates'),
        Index('ix_observation_network_time', 'session_network_id', 'observed_at'),
        Index('ix_observation_location', 'latitude', 'longitude', sqlite_where=text("location_status = 'valid'")),
    )


class ImportIssue(Base):
    __tablename__ = 'import_issue'
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey('scan_session.id', ondelete='CASCADE'), index=True)
    line_number: Mapped[int | None] = mapped_column(Integer)
    severity: Mapped[str] = mapped_column(Text)
    code: Mapped[str] = mapped_column(Text)
    message: Mapped[str] = mapped_column(Text)
    source_excerpt: Mapped[str | None] = mapped_column(Text)
    session: Mapped[ScanSession] = relationship(back_populates='issues')
    __table_args__ = (
        CheckConstraint("severity IN ('warning','error')", name='severity'),
        CheckConstraint('line_number IS NULL OR line_number > 0', name='line_number'),
        CheckConstraint('source_excerpt IS NULL OR length(source_excerpt) <= 500', name='excerpt_length'),
    )
