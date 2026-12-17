"""Print-only parser inspection, separate from database import and ASGI startup."""
from .parsers.base import ParsedObservation, ParseIssue
from .parsers.registry import parse_file


def main(filename, options=None):
    count = 0
    failed = False
    for event in parse_file(filename, options):
        if isinstance(event, ParsedObservation):
            count += 1
            print(f'{event.observed_at.isoformat()} {event.mac} {event.ssid!r}')
        elif isinstance(event, ParseIssue):
            print(f'{event.severity}: line {event.line_number}: {event.code}: {event.message!r}')
            failed |= event.severity == 'error'
    print(f'Observations: {count}')
    return 1 if failed else 0


def cli():
    import argparse
    from datetime import date
    from .parsers.base import ParseOptions
    parser = argparse.ArgumentParser(description='Inspect NetStumbler text (no database writes)')
    parser.add_argument('filename')
    parser.add_argument('--encoding', default='utf-8-sig')
    parser.add_argument('--date', type=date.fromisoformat, dest='date_override')
    args = parser.parse_args()
    try:
        return main(args.filename, ParseOptions(encoding=args.encoding, date_override=args.date_override))
    except OSError as exc:
        parser.exit(1, f'Cannot read input: {exc}\n')


if __name__ == '__main__':
    raise SystemExit(cli())
