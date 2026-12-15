from io import BytesIO
from pathlib import Path
from datetime import date, timezone

import pytest
from wardriving.parsers.base import ParsedObservation, ParseIssue, ParseOptions
from wardriving.parsers.netstumbler_text import parse, unwrap
from wardriving.parsers.registry import detect, parse_file

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / 'tests/fixtures/netstumbler'
SOURCE = (FIX / 'observation-history.txt').read_bytes()
HEADER = b'\n'.join(SOURCE.splitlines()[:4]) + b'\n'
ROW = SOURCE.splitlines()[4]


def records(data, options=None):
    return [e for e in parse(BytesIO(data), options) if isinstance(e, ParsedObservation)]


@pytest.mark.parametrize('name,count,unique,networks', [
    ('session1', 44, 44, 44), ('session7-nogps.txt', 1362, 1313, 197),
    ('session7-nogps-subsample.txt', 200, 180, 48)])
def test_real_samples(name, count, unique, networks):
    events = list(parse_file(ROOT / 'sample_data' / name))
    assert not [e for e in events if isinstance(e, ParseIssue)]
    rows = [e for e in events if isinstance(e, ParsedObservation)]
    assert len(rows) == count
    assert len({r.record_fingerprint for r in rows}) == unique
    assert len({(r.mac, r.ssid) for r in rows}) == networks
    assert all(r.observed_at.tzinfo == timezone.utc for r in rows)
    if name == 'session1':
        assert all(r.longitude < 0 for r in rows)
    else:
        assert all(r.latitude is None and r.longitude is None for r in rows)


def test_history_and_content():
    rows = records(SOURCE)
    assert len(rows) == 5
    assert rows[0].record_fingerprint == rows[1].record_fingerprint
    assert len({r.record_fingerprint for r in rows}) == 4
    assert [r.ssid for r in records((FIX / 'ssid-content.txt').read_bytes())] == [
        'Lab (guest)', 'Lab ', ' Lab', '']
    assert unwrap('( DDGuestWiFi  )') == 'DDGuestWiFi '


@pytest.mark.parametrize('data', [b'', HEADER, b'garbage', b'\x00\xff'])
def test_invalid_empty_inputs(data):
    assert any(e.fatal for e in parse(BytesIO(data)) if isinstance(e, ParseIssue))


def test_headers_comments_bom_crlf_single_record():
    data = b'\xef\xbb\xbf# comment\n\n' + HEADER + b'# comment\n' + ROW + b'\n'
    rows = records(data.replace(b'\n', b'\r\n'))
    assert len(rows) == 1
    assert rows[0].source_line_number == 8


@pytest.mark.parametrize('column,value,code,retained', [
    (4, b'( bad )', 'identity_time', False),
    (5, b'not a time', 'identity_time', False),
    (0, b'N 91', 'coordinates', True),
    (1, b'E nan', 'coordinates', True),
    (6, b'bad', 'signal', True),
    (10, b'bad', 'radio_integer', True),
])
def test_bad_fields(column, value, code, retained):
    fields = ROW.split(b'\t'); fields[column] = value
    events = list(parse(BytesIO(HEADER + b'\t'.join(fields))))
    assert any(isinstance(e, ParseIssue) and e.code == code and e.line_number == 5 for e in events)
    assert len([e for e in events if isinstance(e, ParsedObservation)]) == int(retained)


def test_missing_date_override():
    header = b'\n'.join(HEADER.splitlines()[:3]) + b'\n'
    assert not records(header + ROW)
    assert records(header + ROW, ParseOptions(date_override=date(2021, 1, 1)))[0].observed_at.year == 2021


def test_encoding_override():
    data = HEADER + ROW.replace(b'Alpha', b'Caf\xe9')
    assert not records(data)
    assert records(data, ParseOptions(encoding='cp1252'))[0].ssid == 'Café'


def test_midnight_explicit_dates_and_fingerprint():
    late = ROW.replace(b'10:00:00', b'23:59:59')
    early = ROW.replace(b'10:00:00', b'00:00:01')
    events = list(parse(BytesIO(HEADER + late + b'\n' + early)))
    rows = [e for e in events if isinstance(e, ParsedObservation)]
    assert (rows[1].observed_at - rows[0].observed_at).total_seconds() == 2
    assert any(isinstance(e, ParseIssue) and e.code == 'midnight_inferred' for e in events)
    rows = records(HEADER + ROW + b'\n# $DateGMT: 2020-01-03\n' + ROW)
    assert rows[0].record_fingerprint != rows[1].record_fingerprint


def test_out_of_order_and_limits():
    events = list(parse(BytesIO(HEADER + ROW + b'\n' + ROW.replace(b'10:00:00', b'09:00:00'))))
    assert any(isinstance(e, ParseIssue) and e.code == 'out_of_order' for e in events)
    for options, code in [(ParseOptions(max_line_bytes=5), 'line_limit'),
                          (ParseOptions(max_records=1), 'record_limit')]:
        assert any(isinstance(e, ParseIssue) and e.code == code and e.fatal
                   for e in parse(BytesIO(SOURCE), options))


def test_registry_and_forced_format(tmp_path):
    assert detect(SOURCE).supported
    assert not detect(b'\x00binary').supported
    path = tmp_path / 'extensionless'
    path.write_bytes(SOURCE)
    assert any(isinstance(e, ParsedObservation) for e in parse_file(path))
    assert not any(isinstance(e, ParsedObservation) for e in parse_file(path, format_id='ns1'))


def test_mixed_gps_and_missing_signal():
    rows = records((FIX / 'mixed-gps.txt').read_bytes())
    assert [(r.latitude, r.longitude) for r in rows] == [(None, None), (10, 20), (-10, -20)]
    rows = records((FIX / 'no-gps.txt').read_bytes())
    assert rows[1].signal_status == 'unavailable'
    assert rows[1].signal_raw == -32618
