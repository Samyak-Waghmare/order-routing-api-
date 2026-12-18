"""Two (or more) callers at the same moment must never get the same driver or truck."""
import sqlite3
import threading

import pytest

from app import db
from app.config import Settings
from app.loader import DRIVER_COLUMNS, TRUCK_COLUMNS
from app.service import RoutingService, bootstrap
from tests.conftest import make_order, write_csv


@pytest.fixture
def three_pair_settings(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    write_csv(data / "drivers.csv", DRIVER_COLUMNS, [
        (f"D{i}", f"Driver {i}", "LMV", "false", "DEL", "0", "true", "4.0") for i in range(3)
    ])
    write_csv(data / "trucks.csv", TRUCK_COLUMNS, [
        (f"T{i}", "mini", "750", "4.0", "1800", "false", "false", "DEL", "available") for i in range(3)
    ])
    settings = Settings(db_path=tmp_path / "routing.db", data_dir=data)
    bootstrap(settings)
    return settings


def test_parallel_requests_never_share_a_driver_or_truck(three_pair_settings):
    service = RoutingService(three_pair_settings)
    callers = 8
    start = threading.Barrier(callers)
    outcomes, errors = [], []

    def worker(n: int) -> None:
        try:
            start.wait()
            outcomes.append(service.route(make_order(order_id=f"P{n}")))
        except Exception as exc:  # pragma: no cover - surfaced by the assert below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(callers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assigned = [o.body for o in outcomes if o.status == "assigned"]
    assert len(assigned) == 3
    assert len({a["driver"]["driver_id"] for a in assigned}) == 3
    assert len({a["truck"]["truck_id"] for a in assigned}) == 3
    rejected = [o.body for o in outcomes if o.status == "unroutable"]
    assert len(rejected) == callers - 3
    assert all(r["retryable"] for r in rejected)  # they only lost the race, so a retry can work


def test_database_refuses_a_double_booking(three_pair_settings):
    conn = db.connect(three_pair_settings.db_path)
    try:
        common = dict(request_hash="h", driver_id="D0", depot="DEL", estimated_hours=1.0, order={}, details={})
        db.insert_assignment(conn, order_id="X1", truck_id="T0", **common)
        with pytest.raises(sqlite3.IntegrityError):
            db.insert_assignment(conn, order_id="X2", truck_id="T1", **common)  # same driver, both open
    finally:
        conn.close()
