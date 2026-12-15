"""
Ingest netstumbler data.
When GPS is inactive we seem to pick up multiples ofthe same SSID.
So filter those out.

csv value positions
0=latitude
1=longitude
2=SSID
3=type
4=BSSID or mac address
5=time spotted in gmt
6=signal to noise
7=name - no idea what this is
8=flags
9=channel bits
10=bcn interval
11=data rate
12=last channel
"""
import re
import hashlib
from datetime import datetime

pdate = r'\d{4}-\d{2}-\d{2}'
pdata_field = r'\(\s*(.*?)\s*\)' # used for stripping away () from strings

def strip_parens(str) -> str:
    m = re.search(pdata_field, str)
    return m.group(1)


class Record:
    def __init__(self, c: list):
        self.lat = c[0]
        self.long = c[1]
        self.ssid = strip_parens(c[2])
        self.type = c[3]
        self.mac = strip_parens(c[4])
        self.time = c[5]
        self.snr = c[6]
        self.name = strip_parens(c[7])
        self.flags = c[8]
        self.chl_bits = c[9]
        self.bcn_intvl = c[10]
        self.data_rate = c[11]
        self.last_channel = c[12]

    def __eq__(self, value):
        r1 = self.mac + self.ssid + self.time
        r2 = value.mac + value.ssid + value.time
        return r1 == r2
    
    def __repr__(self):
        return f'( {self.ssid} ) - ({self.mac})'

    def hashify(self):
        return hashlib.md5(
            self.mac.encode()+self.ssid.encode()).hexdigest()

class Session:

    @property
    def scan_date(self):
        return self._scan_date
    @scan_date.setter
    def scan_date(self, value):
        self._scan_date = datetime.strptime(value, '%Y-%m-%d')
    @property
    def first_record(self):
        return self._first_record
    @first_record.setter
    def first_record(self, value):
        self._first_record = value
    @property
    def last_record(self):
        return self._last_record
    @last_record.setter
    def last_record(self, value):
        self._last_record = value
    @property
    def duration(self):
        start = datetime.strptime(self.first_record.time, '%H:%M:%S (%Z)')
        start = datetime.combine(self.scan_date, start.time())
        end = datetime.strptime(self.last_record.time, '%H:%M:%S (%Z)')
        end = datetime.combine(self.scan_date, end.time())
        duration = end - start
        return duration


def main(filename, options=None):
    """Inspect a capture without deduplicating or persisting observations."""
    from wardriving.parsers.base import ParsedObservation, ParseIssue
    from wardriving.parsers.registry import parse_file
    count = 0
    failed = False
    for event in parse_file(filename, options):
        if isinstance(event, ParsedObservation):
            count += 1
            print(f'{event.observed_at.isoformat()} {event.mac} {event.ssid!r}')
        elif isinstance(event, ParseIssue):
            print(f'{event.severity}: line {event.line_number}: {event.code}: {event.message}')
            failed |= event.severity == 'error'
    print(f'Observations: {count}')
    return 1 if failed else 0


if __name__ == '__main__':
    import argparse
    from datetime import date
    from wardriving.parsers.base import ParseOptions
    parser = argparse.ArgumentParser(description='Inspect NetStumbler text (no database writes)')
    parser.add_argument('filename')
    parser.add_argument('--encoding', default='utf-8-sig')
    parser.add_argument('--date', type=date.fromisoformat, dest='date_override')
    args = parser.parse_args()
    try:
        raise SystemExit(main(args.filename, ParseOptions(
            encoding=args.encoding, date_override=args.date_override)))
    except OSError as exc:
        parser.exit(1, f'Cannot read input: {exc}\n')
