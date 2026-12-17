from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal
import hashlib
import json


@dataclass(frozen=True)
class ParseOptions:
    encoding: str = 'utf-8-sig'
    date_override: date | None = None
    max_line_bytes: int = 65536
    max_records: int = 1_000_000

    def __post_init__(self):
        if self.max_line_bytes < 1 or self.max_records < 1:
            raise ValueError('Parser limits must be positive')


@dataclass(frozen=True)
class FormatProbe:
    adapter_id: str
    confidence: float
    variant: str | None
    supported: bool
    reason: str = ''


@dataclass(frozen=True)
class SessionMetadata:
    creator: str
    variant: str
    date: date | None
    encoding: str
    parser_version: str = 'netstumbler-text-v1'


@dataclass(frozen=True)
class ParseIssue:
    severity: Literal['warning', 'error']
    code: str
    line_number: int | None
    message: str
    fatal: bool = False


def fingerprint_input(raw_fields, observed_at):
    """Versioned canonical input shared with collision checks on stored records."""
    return json.dumps(['netstumbler-record-v1', raw_fields, observed_at.isoformat()],
                      ensure_ascii=False, separators=(',', ':'))


@dataclass(frozen=True)
class ParsedObservation:
    mac: str
    ssid: str
    observed_at: datetime
    latitude: float | None
    longitude: float | None
    location_status: str
    network_type: str
    snr_raw: int | None
    signal_raw: int | None
    noise_raw: int | None
    signal_status: str
    source_name: str | None
    flags_raw: str
    channel_bits_raw: str
    beacon_interval_raw: int | None
    data_rate_raw: int | None
    channel: int | None
    raw_fields: tuple[str, ...]
    source_line_number: int
    signal_unit: str = 'netstumbler_raw'

    @property
    def fingerprint_input(self) -> str:
        return fingerprint_input(self.raw_fields, self.observed_at)

    @property
    def record_fingerprint(self) -> str:
        return hashlib.sha256(self.fingerprint_input.encode('utf-8')).hexdigest()


ParseEvent = SessionMetadata | ParsedObservation | ParseIssue
