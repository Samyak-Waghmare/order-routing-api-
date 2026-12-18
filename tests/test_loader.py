"""CSV loading must survive bad rows and say exactly what it skipped."""
import pytest

from app.loader import DRIVER_COLUMNS, TRUCK_COLUMNS, DataFileError, load_drivers, load_trucks
from tests.conftest import PROJECT_DATA, write_csv


def test_real_files_load_cleanly():
    drivers, d_report = load_drivers(PROJECT_DATA / "drivers.csv")
    trucks, t_report = load_trucks(PROJECT_DATA / "trucks.csv")
    assert len(drivers) == 30 and d_report.rejected == []
    assert len(trucks) == 32 and t_report.rejected == []


def test_bad_driver_rows_are_rejected_with_reasons(tmp_path):
    path = tmp_path / "drivers.csv"
    write_csv(path, DRIVER_COLUMNS, [
        ("D1", "Good", "LMV", "false", "DEL", "1", "true", "4.0"),
        ("D2", "Bad bool", "LMV", "maybe", "DEL", "1", "true", "4.0"),
        ("D3", "Bad depot", "LMV", "false", "PUN", "1", "true", "4.0"),
        ("D4", "Negative hours", "LMV", "false", "DEL", "-2", "true", "4.0"),
        ("D5", "Rating too high", "LMV", "false", "DEL", "1", "true", "7"),
        ("D6", "", "LMV", "false", "DEL", "1", "true", "4.0"),
        ("D7", "Not a number", "HMV", "true", "DEL", "two", "true", "4.0"),
        (" d8 ", " Padded ", "hmv", "TRUE", "del", "0", "True", "4.5"),
    ])
    drivers, report = load_drivers(path)
    assert [d.driver_id for d in drivers] == ["D1", "d8"]
    padded = drivers[1]
    assert (padded.licence_class, padded.depot, padded.hazmat_certified) == ("HMV", "DEL", True)
    rejected = {r["id"]: r["problems"] for r in report.rejected}
    assert set(rejected) == {"D2", "D3", "D4", "D5", "D6", "D7"}
    assert any("hazmat_certified" in p for p in rejected["D2"])
    assert any("name is blank" in p for p in rejected["D6"])
    assert report.rejected[0]["line"] == 3


def test_conflicting_duplicates_are_all_rejected_identical_ones_kept_once(tmp_path):
    path = tmp_path / "drivers.csv"
    same = ("D1", "Same", "LMV", "false", "DEL", "1", "true", "4.0")
    write_csv(path, DRIVER_COLUMNS, [
        same, same,
        ("D2", "First", "LMV", "false", "DEL", "1", "true", "4.0"),
        ("D2", "Second", "HMV", "true", "DEL", "1", "true", "4.0"),
    ])
    drivers, report = load_drivers(path)
    assert [d.driver_id for d in drivers] == ["D1"]
    assert [r["id"] for r in report.rejected] == ["D2", "D2"]
    assert len(report.warnings) == 1


def test_truck_checks(tmp_path):
    path = tmp_path / "trucks.csv"
    write_csv(path, TRUCK_COLUMNS, [
        ("T1", "mini", "750", "4", "1800", "false", "false", "DEL", "available"),
        ("T2", "mini", "0", "4", "1800", "false", "false", "DEL", "available"),        # no capacity
        ("T3", "lcv", "2000", "12", "1500", "false", "false", "DEL", "available"),     # GVW below payload
        ("T4", "lcv", "2000", "12", "4500", "false", "false", "DEL", "broken"),        # unknown status
        ("T5", "reefer", "3000", "18", "7400", "false", "false", "DEL", "available"),  # reefer type, flag false
    ])
    trucks, report = load_trucks(path)
    assert [t.truck_id for t in trucks] == ["T1", "T5"]
    assert {r["id"] for r in report.rejected} == {"T2", "T3", "T4"}
    assert report.warnings[0]["id"] == "T5"


def test_missing_column_is_fatal(tmp_path):
    path = tmp_path / "trucks.csv"
    write_csv(path, [c for c in TRUCK_COLUMNS if c != "gvw_kg"], [])
    with pytest.raises(DataFileError, match="gvw_kg"):
        load_trucks(path)
