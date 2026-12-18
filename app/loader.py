"""Loading drivers.csv and trucks.csv without trusting them.

Each row is checked on its own. A bad row is skipped and reported (file, line, ID,
problems) instead of stopping the service or being half-loaded. Rules:

- missing or blank required value, unparseable number or boolean: reject the row
- value out of range (unknown depot, rating outside 1 to 5, negative hours,
  non-positive capacity, GVW lower than payload): reject the row
- the same ID twice with identical values: keep one copy, add a warning
- the same ID twice with different values: reject every copy, because we cannot
  tell which one is right and a wrong driver or truck record is worse than a missing one
- suspicious but usable (truck type says reefer but refrigerated is false): load it,
  trust the explicit flag, add a warning
- a missing column in the header is fatal: the file is not what we expect
"""
import csv
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from app.domain import DEPOTS, LICENCE_CLASSES, TRUCK_STATUSES, TRUCK_TYPES, Driver, Truck

DRIVER_COLUMNS = [
    "driver_id", "name", "licence_class", "hazmat_certified", "depot",
    "hours_driven_today", "on_duty", "rating",
]
TRUCK_COLUMNS = [
    "truck_id", "type", "capacity_kg", "capacity_m3", "gvw_kg",
    "refrigerated", "hazmat_approved", "depot", "status",
]


class DataFileError(Exception):
    """The file cannot be used at all (missing, or wrong columns)."""


@dataclass
class LoadReport:
    file: str
    loaded: int = 0
    rejected: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "file": self.file,
            "loaded": self.loaded,
            "rejected": self.rejected,
            "warnings": self.warnings,
        }


class _RowErrors(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


class _Row:
    """Reads typed values from one CSV row and collects every problem it finds."""

    def __init__(self, raw: dict):
        self.raw = raw
        self.problems: list[str] = []

    def text(self, key: str) -> str:
        value = (self.raw.get(key) or "").strip()
        if not value:
            self.problems.append(f"{key} is blank")
        return value

    def number(self, key: str, *, minimum: float | None = None, maximum: float | None = None,
               exclusive_min: bool = False) -> float:
        value = self.text(key)
        if not value:
            return 0.0
        try:
            number = float(value)
        except ValueError:
            self.problems.append(f"{key} is not a number ({value!r})")
            return 0.0
        if number != number or number in (float("inf"), float("-inf")):
            self.problems.append(f"{key} is not a finite number ({value!r})")
            return 0.0
        if minimum is not None and (number <= minimum if exclusive_min else number < minimum):
            self.problems.append(f"{key} must be {'above' if exclusive_min else 'at least'} {minimum:g} (got {value})")
        if maximum is not None and number > maximum:
            self.problems.append(f"{key} must be at most {maximum:g} (got {value})")
        return number

    def boolean(self, key: str) -> bool:
        value = self.text(key).lower()
        if not value:
            return False
        if value not in ("true", "false"):
            self.problems.append(f"{key} must be true or false (got {value!r})")
            return False
        return value == "true"

    def choice(self, key: str, allowed: set[str], *, upper: bool = False) -> str:
        value = self.text(key)
        value = value.upper() if upper else value.lower()
        if value and value not in allowed:
            self.problems.append(f"{key} must be one of {sorted(allowed)} (got {value!r})")
        return value

    def done(self) -> None:
        if self.problems:
            raise _RowErrors(self.problems)


def _parse_driver(raw: dict) -> Driver:
    row = _Row(raw)
    driver = Driver(
        driver_id=row.text("driver_id"),
        name=row.text("name"),
        licence_class=row.choice("licence_class", LICENCE_CLASSES, upper=True),
        hazmat_certified=row.boolean("hazmat_certified"),
        depot=row.choice("depot", set(DEPOTS), upper=True),
        hours_driven_today=row.number("hours_driven_today", minimum=0, maximum=24),
        on_duty=row.boolean("on_duty"),
        rating=row.number("rating", minimum=1, maximum=5),
    )
    row.done()
    return driver


def _parse_truck(raw: dict) -> Truck:
    row = _Row(raw)
    truck = Truck(
        truck_id=row.text("truck_id"),
        type=row.text("type").lower(),
        capacity_kg=row.number("capacity_kg", minimum=0, exclusive_min=True),
        capacity_m3=row.number("capacity_m3", minimum=0, exclusive_min=True),
        gvw_kg=row.number("gvw_kg", minimum=0, exclusive_min=True),
        refrigerated=row.boolean("refrigerated"),
        hazmat_approved=row.boolean("hazmat_approved"),
        depot=row.choice("depot", set(DEPOTS), upper=True),
        status=row.choice("status", TRUCK_STATUSES),
    )
    if not row.problems and truck.gvw_kg < truck.capacity_kg:
        row.problems.append(
            f"gvw_kg ({truck.gvw_kg:g}) is lower than capacity_kg ({truck.capacity_kg:g}); "
            f"gross weight must include the payload"
        )
    row.done()
    return truck


def _truck_warnings(truck: Truck) -> list[str]:
    warnings = []
    if truck.type not in TRUCK_TYPES:
        warnings.append(f"unknown truck type {truck.type!r}; routing uses the capacity and flags only")
    is_reefer_type = truck.type.startswith("reefer")
    if is_reefer_type != truck.refrigerated:
        warnings.append(
            f"type {truck.type!r} does not match refrigerated={str(truck.refrigerated).lower()}; "
            f"trusting the refrigerated flag"
        )
    return warnings


def _load(path: Path, columns: list[str], id_column: str, parse, warn=None) -> tuple[list, LoadReport]:
    if not path.exists():
        raise DataFileError(f"{path} does not exist")
    report = LoadReport(file=path.name)
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        header = [h.strip() for h in (reader.fieldnames or [])]
        missing = [c for c in columns if c not in header]
        if missing:
            raise DataFileError(f"{path.name} is missing columns: {', '.join(missing)}")
        reader.fieldnames = header

        parsed: dict[str, list[tuple[int, object]]] = defaultdict(list)
        for line_no, raw in enumerate(reader, start=2):
            record_id = (raw.get(id_column) or "").strip() or None
            if None in raw:  # more cells than header columns
                report.rejected.append({"line": line_no, "id": record_id, "problems": ["row has extra cells"]})
                continue
            try:
                record = parse(raw)
            except _RowErrors as err:
                report.rejected.append({"line": line_no, "id": record_id, "problems": err.problems})
                continue
            parsed[getattr(record, id_column)].append((line_no, record))

    records = []
    for record_id, copies in parsed.items():
        lines = [line for line, _ in copies]
        if len({rec for _, rec in copies}) > 1:
            for line, _ in copies:
                report.rejected.append({
                    "line": line, "id": record_id,
                    "problems": [f"{id_column} {record_id} appears on lines {lines} with different values"],
                })
            continue
        line, record = copies[0]
        if len(copies) > 1:
            report.warnings.append({
                "line": line, "id": record_id,
                "warning": f"identical duplicate rows on lines {lines}; loaded once",
            })
        if warn:
            for message in warn(record):
                report.warnings.append({"line": line, "id": record_id, "warning": message})
        records.append(record)

    report.loaded = len(records)
    report.rejected.sort(key=lambda r: r["line"])
    return records, report


def load_drivers(path: Path) -> tuple[list[Driver], LoadReport]:
    return _load(path, DRIVER_COLUMNS, "driver_id", _parse_driver)


def load_trucks(path: Path) -> tuple[list[Truck], LoadReport]:
    return _load(path, TRUCK_COLUMNS, "truck_id", _parse_truck, _truck_warnings)
