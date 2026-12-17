"""Streaming NetStumbler text reader. No persistence or deduplication here."""
import codecs
import math
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import BinaryIO, Iterator

from .base import (FormatProbe, ParseEvent, ParseIssue, ParseOptions,
                   ParsedObservation, SessionMetadata)

VARIANTS = ('wi-scan with extensions', 'wi-scan summary with extensions')
COLUMNS = ('Latitude', 'Longitude', '( SSID )', 'Type', '( BSSID )',
           'Time (GMT)', '[ SNR Sig Noise ]', '# ( Name )', 'Flags',
           'Channelbits', 'BcnIntvl', 'DataRate', 'LastChannel')


def sniff(prefix: bytes) -> FormatProbe:
    text = prefix.decode('utf-8-sig', errors='replace')
    variant = next((v for v in VARIANTS if f'# $Format: {v}' in text), None)
    supported = bool(variant and '# $Creator:' in text and
                     '# ' + '\t'.join(COLUMNS) in text and b'\x00' not in prefix)
    return FormatProbe('netstumbler_text', 1.0 if supported else 0.0,
                       variant, supported, '' if supported else 'Unrecognized text headers')


def unwrap(value: str) -> str:
    if not (value.startswith('(') and value.endswith(')')):
        raise ValueError('Malformed parenthesized field')
    value = value[1:-1]
    if value.startswith(' '):
        value = value[1:]
    if value.endswith(' '):
        value = value[:-1]
    return value


def coordinate(value: str, hemispheres: str, limit: int) -> float:
    match = re.fullmatch(r'([NSEW])\s+(\d+(?:\.\d+)?)', value)
    if not match or match[1] not in hemispheres:
        raise ValueError('Invalid coordinate')
    number = float(match[2])
    if not math.isfinite(number) or number > limit:
        raise ValueError('Coordinate outside range')
    return -number if match[1] in 'SW' else number


def parse(stream: BinaryIO, options: ParseOptions | None = None) -> Iterator[ParseEvent]:
    options = options or ParseOptions()
    try:
        encoding = codecs.lookup(options.encoding).name
        if encoding not in ('utf-8', 'utf-8-sig', 'cp1252', 'ascii', 'iso8859-1'):
            raise LookupError
    except LookupError:
        yield ParseIssue('error', 'encoding', None, 'Unsupported encoding override', True)
        return
    creator = variant = None
    columns = False
    current_date = options.date_override
    previous = None
    accepted = candidates = 0
    line_number = 0
    while True:
        data = stream.readline(options.max_line_bytes + 1)
        if not data:
            break
        line_number += 1
        if len(data) > options.max_line_bytes:
            yield ParseIssue('error', 'line_limit', line_number, 'Line exceeds byte limit', True)
            return
        try:
            line = data.decode(encoding).rstrip('\r\n')
            if line_number == 1:
                line = line.removeprefix('\ufeff')
        except UnicodeError:
            yield ParseIssue('error', 'decode', line_number,
                             'Cannot decode source; supply an explicit encoding override', True)
            return
        if '\x00' in line:
            yield ParseIssue('error', 'binary_input', line_number, 'Binary input is unsupported', True)
            return
        if not line.strip():
            continue
        if line.startswith('#'):
            if line.startswith('# $Creator: '):
                creator = line[len('# $Creator: '):]
            elif line.startswith('# $Format: '):
                variant = line[len('# $Format: '):]
                if variant not in VARIANTS:
                    yield ParseIssue('error', 'unsupported_format', line_number, 'Unsupported text variant', True)
                    return
            elif line.startswith('# Latitude'):
                columns = tuple(line[2:].split('\t')) == COLUMNS
                if not columns:
                    yield ParseIssue('error', 'columns', line_number, 'Unsupported column header', True)
                    return
            elif line.startswith('# $DateGMT: '):
                try:
                    current_date = date.fromisoformat(line[len('# $DateGMT: '):])
                    previous = None
                except ValueError:
                    yield ParseIssue('error', 'date', line_number, 'Invalid date header', True)
                    return
            if creator and variant and columns:
                yield SessionMetadata(creator, variant, current_date, encoding)
            continue
        if not (creator and variant and columns):
            yield ParseIssue('error', 'headers', line_number, 'Required format headers missing', True)
            return
        candidates += 1
        if candidates > options.max_records:
            yield ParseIssue('error', 'record_limit', line_number, 'Record limit exceeded', True)
            return
        fields = tuple(line.split('\t'))
        if len(fields) != 13:
            yield ParseIssue('error', 'field_count', line_number, 'Expected 13 tab-separated fields')
            continue
        try:
            ssid, mac = unwrap(fields[2]), unwrap(fields[4]).lower()
            if not re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}', mac):
                raise ValueError('Invalid MAC address')
            clock = datetime.strptime(fields[5], '%H:%M:%S (GMT)').time()
            if current_date is None:
                raise ValueError('Missing date; supply an explicit date override')
        except ValueError as exc:
            yield ParseIssue('error', 'identity_time', line_number, str(exc))
            continue
        if previous is not None and clock < previous:
            if previous >= time(23) and clock <= time(1):
                try:
                    current_date += timedelta(days=1)
                except OverflowError:
                    yield ParseIssue('error', 'date_overflow', line_number, 'Date exceeds supported range', True)
                    return
                yield ParseIssue('warning', 'midnight_inferred', line_number, 'Inferred next UTC date')
            else:
                yield ParseIssue('warning', 'out_of_order', line_number, 'Time moved backward; retained current date')
        previous = clock
        observed_at = datetime.combine(current_date, clock, timezone.utc)
        latitude = longitude = None
        location_status = 'missing'
        if fields[0] or fields[1]:
            try:
                latitude = coordinate(fields[0], 'NS', 90)
                longitude = coordinate(fields[1], 'EW', 180)
                if latitude == longitude == 0:
                    latitude = longitude = None
                else:
                    location_status = 'valid'
            except ValueError:
                latitude = longitude = None
                location_status = 'invalid'
                yield ParseIssue('warning', 'coordinates', line_number, 'Invalid GPS; observation retained without location')
        snr = signal = noise = None
        signal_status = 'unknown'
        match = re.fullmatch(r'\[\s*(-?\d+)\s+(-?\d+)\s+(-?\d+)\s*\]', fields[6])
        if match and all(len(v.lstrip('-')) <= 10 for v in match.groups()):
            snr, signal, noise = map(int, match.groups())
            signal_status = 'unavailable' if signal == noise == -32618 else 'reported'
            if signal_status == 'reported' and (snr < 0 or signal < 0 or noise < 0):
                signal_status = 'unknown'
                yield ParseIssue('warning', 'signal_range', line_number, 'Unusual raw signal values; units unknown')
        else:
            yield ParseIssue('warning', 'signal', line_number, 'Invalid signal triple retained raw')
        try:
            name = unwrap(fields[7].removeprefix('# '))
        except ValueError:
            name = None
            yield ParseIssue('warning', 'name', line_number, 'Invalid name wrapper retained raw')
        numbers = []
        for index in (10, 11, 12):
            try:
                number = int(fields[index])
                if number < 0 or number > 2**63 - 1 or (index == 12 and number == 0):
                    raise ValueError
                numbers.append(number)
            except ValueError:
                numbers.append(None)
                yield ParseIssue('warning', 'radio_integer', line_number, f'Invalid numeric field {index}; retained raw')
        accepted += 1
        yield ParsedObservation(mac, ssid, observed_at, latitude, longitude,
                                location_status, fields[3], snr, signal, noise,
                                signal_status, name, fields[8], fields[9],
                                *numbers, fields, line_number)
    if not accepted:
        yield ParseIssue('error', 'no_records', None, 'No valid observations found', True)
