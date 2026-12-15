"""The CLI delegates parsing; it never filters by MAC/SSID."""
from pathlib import Path

from main import main

FIXTURES = Path(__file__).parent / 'fixtures' / 'netstumbler'


def test_cli_preserves_repeated_sightings(capsys):
    assert main(FIXTURES / 'observation-history.txt') == 0
    assert 'Observations: 5' in capsys.readouterr().out


def test_cli_reports_invalid_input(tmp_path, capsys):
    source = tmp_path / 'bad.txt'
    source.write_text('not a scan')
    assert main(source) == 1
    assert 'unsupported_format' in capsys.readouterr().out
