import csv
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.domain import Driver, Truck
from app.loader import DRIVER_COLUMNS, TRUCK_COLUMNS
from app.main import create_app
from app.schemas import Order

PROJECT_DATA = Path(__file__).resolve().parent.parent / "data"

# A small Delhi fleet (plus one Mumbai driver and truck) where every outcome is easy to predict.
DRIVERS = [
    # id,   name,        licence, hazmat, depot, hours, on_duty, rating
    ("D1", "Plain LMV",   "LMV", "false", "DEL", "1.0", "true",  "4.0"),
    ("D2", "Hazmat HMV",  "HMV", "true",  "DEL", "2.0", "true",  "4.8"),
    ("D3", "Tired LMV",   "LMV", "false", "DEL", "8.8", "true",  "4.9"),
    ("D4", "Off duty",    "HMV", "false", "DEL", "0",   "false", "5.0"),
    ("D5", "Mumbai LMV",  "LMV", "false", "BOM", "0",   "true",  "4.5"),
]
TRUCKS = [
    # id, type,     kg,     m3,     gvw,     reefer,  hazmat,  depot, status
    ("T1", "mini",   "750",  "4.0",  "1800",  "false", "false", "DEL", "available"),
    ("T2", "lcv",    "2000", "12.0", "4500",  "false", "false", "DEL", "available"),
    ("T3", "20ft",   "7000", "38.0", "12000", "false", "true",  "DEL", "available"),
    ("T4", "reefer", "3000", "18.0", "7400",  "true",  "false", "DEL", "available"),
    ("T5", "lcv",    "2000", "12.0", "4500",  "false", "false", "DEL", "maintenance"),
    ("T6", "mini",   "750",  "4.0",  "1800",  "false", "false", "BOM", "available"),
]

DEL_PICKUP = (28.62, 77.21)
DEL_DROP = (28.70, 77.25)


def order_payload(**overrides) -> dict:
    payload = {
        "order_id": "A1",
        "customer": "Test customer",
        "pickup_lat": DEL_PICKUP[0],
        "pickup_lon": DEL_PICKUP[1],
        "drop_lat": DEL_DROP[0],
        "drop_lon": DEL_DROP[1],
        "weight_kg": 300,
        "volume_m3": 1.5,
        "temp_controlled": False,
        "hazmat": False,
        "priority": "standard",
    }
    payload.update(overrides)
    return payload


def make_order(**overrides) -> Order:
    return Order.model_validate(order_payload(**overrides))


def make_driver(**overrides) -> Driver:
    fields = dict(driver_id="DX", name="Test", licence_class="HMV", hazmat_certified=True, depot="DEL",
                  hours_driven_today=0.0, on_duty=True, rating=4.0)
    fields.update(overrides)
    return Driver(**fields)


def make_truck(**overrides) -> Truck:
    fields = dict(truck_id="TX", type="lcv", capacity_kg=2000, capacity_m3=12.0, gvw_kg=4500,
                  refrigerated=True, hazmat_approved=True, depot="DEL", status="available")
    fields.update(overrides)
    return Truck(**fields)


def write_csv(path: Path, columns: list[str], rows) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(columns)
        writer.writerows(rows)


@pytest.fixture
def fleet_dir(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    write_csv(data / "drivers.csv", DRIVER_COLUMNS, DRIVERS)
    write_csv(data / "trucks.csv", TRUCK_COLUMNS, TRUCKS)
    return data


@pytest.fixture
def settings(tmp_path: Path, fleet_dir: Path) -> Settings:
    return Settings(db_path=tmp_path / "routing.db", data_dir=fleet_dir)


@pytest.fixture
def client(settings: Settings):
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture
def real_client(tmp_path: Path):
    """The API loaded with the real CSV files from data/."""
    with TestClient(create_app(Settings(db_path=tmp_path / "real.db", data_dir=PROJECT_DATA))) as test_client:
        yield test_client
