"""M0 source-data baselines, independent of the application parser and ORM.

These tests inventory known, well-formed, single-day fixtures. They do not
implement normalization, datetime resolution, fingerprinting, or ingestion.
Future parser/import tests must assert the same reviewed literal expectations
against their public interfaces, rather than use this helper as an oracle.
"""

from collections import Counter
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "sample_data"
SYNTHETIC = ROOT / "tests" / "fixtures" / "netstumbler"
NO_GPS = ("N 0.0000000", "E 0.0000000")


def raw_rows(path):
    """Inspect source fields verbatim; never strip SSID wrappers/whitespace."""
    rows = [
        tuple(line.split("\t"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    ]
    assert rows, f"Expected data in fixture {path.name}"
    assert {len(row) for row in rows} == {13}, path.name
    return rows


def source_statistics(rows):
    """Count raw tokens, valid only for these already-reviewed fixtures.

    MACs/wrappers are consistently formatted here, so raw identity counts
    match the intended session-network counts. Exact rows include all fields;
    no normalization is needed to demonstrate the old deduplication's loss.
    """
    distinct_rows = set(rows)
    return {
        "rows": len(rows),
        "macs": len({row[4] for row in rows}),
        "mac_ssid_pairs": len({(row[4], row[2]) for row in rows}),
        "distinct_full_rows": len(distinct_rows),
        "exact_duplicates": len(rows) - len(distinct_rows),
        "mac_ssid_clock_keys": len({(row[4], row[2], row[5]) for row in rows}),
        "missing_gps_rows": sum(row[:2] == NO_GPS for row in rows),
        "empty_ssid_rows": sum(row[2] == "(  )" for row in rows),
        "unavailable_signal_rows": sum(
            row[6] == "[ 0 -32618 -32618 ]" for row in rows
        ),
        "network_types": dict(Counter(row[3] for row in rows)),
        "first_clock": min(row[5] for row in rows),
        "last_clock": max(row[5] for row in rows),
    }


# Reviewed source facts: do not regenerate these from a parser under test.
@pytest.mark.parametrize(
    "filename,format_variant,expected",
    [
        (
            "session1",
            "wi-scan summary with extensions",
            {
                "rows": 44,
                "macs": 44,
                "mac_ssid_pairs": 44,
                "distinct_full_rows": 44,
                "exact_duplicates": 0,
                "mac_ssid_clock_keys": 44,
                "missing_gps_rows": 0,
                "empty_ssid_rows": 4,
                "unavailable_signal_rows": 0,
                "network_types": {"BSS": 44},
                "first_clock": "17:10:41 (GMT)",
                "last_clock": "17:12:00 (GMT)",
            },
        ),
        (
            "session7-nogps.txt",
            "wi-scan with extensions",
            {
                "rows": 1362,
                "macs": 197,
                "mac_ssid_pairs": 197,
                "distinct_full_rows": 1313,
                "exact_duplicates": 49,
                "mac_ssid_clock_keys": 1249,
                "missing_gps_rows": 1362,
                "empty_ssid_rows": 159,
                "unavailable_signal_rows": 326,
                "network_types": {"BSS": 1251, "ad-hoc": 111},
                "first_clock": "21:51:53 (GMT)",
                "last_clock": "22:00:31 (GMT)",
            },
        ),
        (
            "session7-nogps-subsample.txt",
            "wi-scan with extensions",
            {
                "rows": 200,
                "macs": 48,
                "mac_ssid_pairs": 48,
                "distinct_full_rows": 180,
                "exact_duplicates": 20,
                "mac_ssid_clock_keys": 173,
                "missing_gps_rows": 200,
                "empty_ssid_rows": 25,
                "unavailable_signal_rows": 57,
                "network_types": {"BSS": 200},
                "first_clock": "21:51:53 (GMT)",
                "last_clock": "21:55:30 (GMT)",
            },
        ),
    ],
    ids=["gps-summary", "no-gps-detail", "no-gps-subsample"],
)
def test_supplied_sample_baseline(filename, format_variant, expected):
    path = SAMPLES / filename
    source = path.read_bytes()
    # Verify original CRLFs and ASCII, without rewriting the private samples.
    assert b"\r\n" in source
    assert b"\n" not in source.replace(b"\r\n", b"")
    lines = source.decode("ascii").splitlines()
    assert "# $Creator: Network Stumbler Version 0.4.0" in lines
    assert f"# $Format: {format_variant}" in lines
    assert "# $DateGMT: 2012-06-29" in lines
    assert source_statistics(raw_rows(path)) == expected


@pytest.mark.parametrize(
    "filename,row_count,mac_count,network_count,distinct_count,missing_gps",
    [
        ("observation-history.txt", 5, 1, 1, 4, 0),
        ("ssid-identities.txt", 4, 3, 4, 4, 0),
        ("later-session.txt", 1, 1, 1, 1, 0),
        ("no-gps.txt", 2, 1, 1, 2, 2),
        ("mixed-gps.txt", 3, 1, 1, 3, 1),
        ("ssid-content.txt", 4, 1, 4, 4, 0),
    ],
)
def test_synthetic_fixture_counts(
    filename, row_count, mac_count, network_count, distinct_count, missing_gps
):
    actual = source_statistics(raw_rows(SYNTHETIC / filename))
    assert actual["rows"] == row_count
    assert actual["macs"] == mac_count
    assert actual["mac_ssid_pairs"] == network_count
    assert actual["distinct_full_rows"] == distinct_count
    assert actual["exact_duplicates"] == row_count - distinct_count
    assert actual["missing_gps_rows"] == missing_gps


def test_history_fixture_isolates_duplicate_time_signal_and_location():
    rows = raw_rows(SYNTHETIC / "observation-history.txt")
    assert rows[0] == rows[1]  # Only this pair should collapse on import.
    for before, after, changed_column in [
        (rows[1], rows[2], 5),  # Time alone changes.
        (rows[2], rows[3], 6),  # Signal alone changes at the same second.
        (rows[3], rows[4], 0),  # Latitude alone changes at the same second.
    ]:
        assert [i for i in range(13) if before[i] != after[i]] == [changed_column]


def test_identity_fixture_covers_renames_shared_ssids_and_empty_ssids():
    rows = raw_rows(SYNTHETIC / "ssid-identities.txt")
    assert rows[0][4] == rows[1][4] == "( 02:00:00:00:00:01 )"
    assert (rows[0][2], rows[1][2]) == ("( Alpha )", "( Renamed )")
    assert rows[1][2] == rows[2][2]  # Same SSID, different MACs.
    assert rows[1][4] != rows[2][4]
    assert rows[3][2] == "(  )"


def test_later_session_reuses_mac_without_reusing_ssid_or_date():
    first_path = SYNTHETIC / "ssid-identities.txt"
    later_path = SYNTHETIC / "later-session.txt"
    first, later = raw_rows(first_path), raw_rows(later_path)
    assert first[0][4] == later[0][4] == "( 02:00:00:00:00:01 )"
    assert later[0][2] == "( Later name )"
    assert later[0][2] not in {row[2] for row in first}
    assert "# $DateGMT: 2020-01-02" in first_path.read_text(encoding="utf-8")
    assert "# $DateGMT: 2020-01-03" in later_path.read_text(encoding="utf-8")


def test_no_gps_fixture_includes_unavailable_signal_without_losing_identity():
    first, second = raw_rows(SYNTHETIC / "no-gps.txt")
    assert first[:2] == second[:2] == NO_GPS
    assert first[2:5] == second[2:5]
    assert first[6] == "[ 15 64 49 ]"
    assert second[6] == "[ 0 -32618 -32618 ]"


def test_mixed_gps_fixture_keeps_located_and_unlocated_sightings_together():
    rows = raw_rows(SYNTHETIC / "mixed-gps.txt")
    assert [row[:2] for row in rows] == [
        NO_GPS,
        ("N 10.0000000", "E 20.0000000"),
        ("S 10.0000000", "W 20.0000000"),
    ]
    assert len({(row[4], row[2]) for row in rows}) == 1


def test_ssid_content_fixture_preserves_wrappers_and_significant_spaces():
    rows = raw_rows(SYNTHETIC / "ssid-content.txt")
    assert [row[2] for row in rows] == [
        "( Lab (guest) )",
        "( Lab  )",
        "(  Lab )",
        "(  )",
    ]
