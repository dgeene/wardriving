# Wardriving
A database for storing netstumbler captures. (Or captures from other wardriving programs down the road)

A 'Session' is an output file produced by running the scanner for a period of time.

I want the database to serve a few purposes.
- Store a list of mac addresses.
- Provide coordinates on when and where this mac address was 'seen' at
- What the name of the network was called at the time that it was seen.'

A few other considerations
- A mac address could technically be seen in multiple sessions. Or locations.
- No duplicates in the master mac address table.

## Plan and implementation status

This is a private localhost hobby application. Preserve distinct observations beneath
one MAC/SSID entry per session, with globally unique MAC records.

- [Implementation plan and milestones](docs/implementation-plan.md)
- [Confirmed decisions and open assumptions](docs/decisions.md)
- [NetStumbler formats and fixture baselines](docs/formats.md)

M0 establishes fixtures and input contracts. M1 adds a streaming NetStumbler
parser in `wardriving/parsers/` and a print-only inspection CLI. Database ingestion
and the web app are not implemented yet.

```shell
.venv/bin/python main.py sample_data/session1
.venv/bin/python main.py path/to/scan.txt --encoding cp1252
```

Use `--date YYYY-MM-DD` only when the export lacks a date; explicit source date
headers take precedence. The CLI preserves all valid source observations and
returns a nonzero exit status for parsing errors. Exact duplicate collapsing is
reserved for the later import service.

## Schema (legacy draft)

The outline below predates the implementation plan. The proposed schema in the
plan supersedes it, including separate session-network and observation records.
MAC/SSID/time alone is not sufficient to deduplicate observations.

Session
A session has data about the capture session
It has a list of mac discovered in that session
```plain
session_id
date
creator
format
start_time = first record
end_time = last record
length - calculated
```


session captures
the capture logs. a mac addr might be seen in multiple captures
possible duplicate macs in 1 session if no gps. we could hash the ssid, mac and time and if the hashes match its a dupe
```plain
capture_id
ssid name
lat
long
time
snr
channelbits
flags
bcn intvl
datarate
lastchannel
fk mac_id
fk session_id
```


Mac
A mac address is seen at a location and with a ssid name at a specific time
```plain
mac_id
mac
```

## Development and tests

Tested with Python 3.12. From the project root:

```shell
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

Runtime dependencies live in `requirements.txt`; `requirements-dev.txt` includes
them and pytest. The pre-M0 baseline is 12 passing tests with pytest 8.3.5 and
SQLAlchemy 2.0.41. Existing parser/database tests are not yet evidence of working
persistence.

Run only the new input-baseline tests:

```shell
.venv/bin/python -m pytest -q tests/test_fixture_baselines.py
```

The supplied text files in `sample_data/` are needed for the full suite, including
an existing legacy test. These files are currently untracked and contain real
scan identifiers; do not publish them automatically. The fabricated fixtures in
`tests/fixtures/netstumbler/` can be checked without private scan data:

```shell
.venv/bin/python -m pytest -q tests/test_fixture_baselines.py -k 'not supplied_sample'
```
