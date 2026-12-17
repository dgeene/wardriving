from datetime import date, datetime
from typing import Generic, Literal, TypeVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

Status = Literal['processing', 'ready', 'ready_with_warnings', 'failed']
StatusFilter = Literal['completed', 'all', 'processing', 'ready', 'ready_with_warnings', 'failed']
T = TypeVar('T')


class ErrorResponse(BaseModel):
    error: str
    message: str
    session_id: int | None = None


class CsrfResponse(BaseModel):
    csrf_token: str


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    limit: int


class Counts(BaseModel):
    source_row_count: int
    accepted_row_count: int
    rejected_row_count: int
    network_count: int
    observation_count: int
    duplicate_row_count: int
    located_observation_count: int
    warning_count: int
    error_count: int
    omitted_issue_count: int


class Issue(BaseModel):
    severity: Literal['warning', 'error']
    code: str
    line_number: int | None
    message: str


class ImportResponse(BaseModel):
    session_id: int
    status: Status
    already_imported: bool
    counts: Counts
    issues: list[Issue]
    duration_seconds: float | None
    gps_coverage: Literal['none', 'partial', 'all']
    error_summary: str | None


class Pagination(BaseModel):
    page: int = Field(1, ge=1, le=1_000_000)
    limit: int = Field(50, ge=1, le=200)


class SessionFilters(Pagination):
    q: str = Field('', max_length=200)
    status: StatusFilter = 'completed'
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None

    @field_validator('start', 'end', mode='before')
    @classmethod
    def blank_time(cls, value):
        return None if value == '' else value

    @model_validator(mode='after')
    def ordered_times(self):
        if self.start and self.end and self.start >= self.end:
            raise ValueError('start must be before end')
        return self


class NetworkFilters(Pagination):
    q: str = Field('', max_length=200)


class UploadOptions(BaseModel):
    model_config = ConfigDict(extra='forbid')
    encoding: Literal['utf-8-sig', 'utf-8', 'ascii', 'cp1252', 'latin-1'] = 'utf-8-sig'
    date_override: date | None = None
    strict: bool = False
    retry_failed: bool = False
    format_id: Literal['netstumbler_text'] | None = None


class Bounds(BaseModel):
    west: float
    south: float
    east: float
    north: float


class SessionSummary(BaseModel):
    id: int
    display_name: str
    original_filename: str
    format_id: str
    format_variant: str | None
    source_creator: str | None
    status: Status
    imported_at: datetime
    observed_start_at: datetime | None
    observed_end_at: datetime | None
    duration_seconds: float | None
    gps_coverage: Literal['none', 'partial', 'all']
    counts: Counts
    error_summary: str | None


class SessionDetail(SessionSummary):
    header_date: date | None
    parser_version: str
    source_size_bytes: int
    completed_at: datetime | None
    import_options: dict
    source_metadata: dict
    bounds: Bounds | None


class NetworkSummary(BaseModel):
    id: int
    session_id: int
    session_name: str
    mac_id: int
    mac: str
    ssid: str
    first_seen_at: datetime | None
    last_seen_at: datetime | None
    observation_count: int
    located_observation_count: int
    channels: list[int]
    channels_truncated: bool


class ObservationSummary(BaseModel):
    id: int
    observed_at: datetime | None
    source_line_number: int
    occurrence_count: int
    latitude: float | None
    longitude: float | None
    location_status: Literal['valid', 'missing', 'invalid']
    network_type: str | None
    snr_raw: int | None
    signal_raw: int | None
    noise_raw: int | None
    signal_status: str
    signal_unit: str
    channel: int | None
    source_name: str | None
    flags_raw: str | None
    channel_bits_raw: str | None
    beacon_interval_raw: int | None
    data_rate_raw: int | None


class ObservationPage(Page[ObservationSummary]):
    network: NetworkSummary


class IssuePage(Page[Issue]):
    omitted_issue_count: int


class MacHistory(Page[NetworkSummary]):
    id: int
    address: str


class MapSelection(BaseModel):
    session_id: int | None = Field(None, ge=1)
    mac_id: int | None = Field(None, ge=1)
    q: str = Field('', max_length=200)
    start: AwareDatetime | None = None
    end: AwareDatetime | None = None
    mode: Literal['networks', 'observations'] = 'networks'

    @field_validator('session_id', 'mac_id', 'start', 'end', mode='before')
    @classmethod
    def blank_filter(cls, value):
        return None if value == '' else value

    @model_validator(mode='after')
    def ordered_times(self):
        if self.start and self.end and self.start >= self.end:
            raise ValueError('start must be before end')
        return self


class MapFilters(MapSelection):
    bbox: str = Field(max_length=200, description='west,south,east,north; west > east wraps the antimeridian')
    limit: int = Field(5000, ge=1, le=5000)

    @field_validator('bbox')
    @classmethod
    def valid_bbox(cls, value):
        from ..services.map_queries import parse_bbox
        parse_bbox(value)
        return value


class PointGeometry(BaseModel):
    type: Literal['Point'] = 'Point'
    coordinates: tuple[float, float]


class SightingProperties(BaseModel):
    observation_id: int
    network_id: int
    session_id: int
    session_name: str
    mac_id: int
    mac: str
    ssid: str
    observed_at: datetime | None
    occurrence_count: int
    matching_observation_count: int
    channel: int | None
    signal_status: str
    signal_unit: str
    snr_raw: int | None
    signal_raw: int | None
    noise_raw: int | None


class SightingFeature(BaseModel):
    type: Literal['Feature'] = 'Feature'
    id: int
    geometry: PointGeometry
    properties: SightingProperties


class MapResponse(BaseModel):
    type: Literal['FeatureCollection'] = 'FeatureCollection'
    mode: Literal['networks', 'observations']
    features: list[SightingFeature]
    matched_count: int
    returned_count: int
    truncated: bool
    limit: int


class FormatCapability(BaseModel):
    id: str
    supported: bool
    variants: list[str]
    note: str
