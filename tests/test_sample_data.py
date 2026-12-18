"""The awkward rows in data/orders.csv, sent one at a time to a fresh service."""
import csv

import pytest

from tests.conftest import PROJECT_DATA

TEXT_FIELDS = {"order_id", "customer", "priority"}


def sample_orders() -> list[dict]:
    with (PROJECT_DATA / "orders.csv").open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    out = []
    for row in rows:
        order = {}
        for key, value in row.items():
            if key in TEXT_FIELDS:
                order[key] = value
            elif value in ("true", "false"):
                order[key] = value == "true"
            else:
                order[key] = float(value)
        out.append(order)
    return out


def sample(order_id: str, occurrence: int = 0) -> dict:
    return [o for o in sample_orders() if o["order_id"] == order_id][occurrence]


def test_health_reports_a_clean_fleet_load(real_client):
    body = real_client.get("/health").json()
    assert body["fleet"] == {"drivers": 30, "trucks": 32}
    assert body["data_load"]["rejected_rows"] == 0


@pytest.mark.parametrize("order_id, rule, code", [
    ("O0026", 2, "truck_weight_too_small"),       # 9,000 kg, the biggest truck takes 7,000
    ("O0020", 2, "truck_volume_too_small"),       # 39.7 m3, the biggest truck holds 38
    ("O0027", 4, "driver_not_hazmat_certified"),  # cold and hazmat in Mumbai, no certified driver there
    ("O0029", 7, "driver_hours_exceeded"),        # Hyderabad to Delhi, about 1,250 km
])
def test_orders_that_can_never_be_routed(real_client, order_id, rule, code):
    res = real_client.post("/orders/route", json=sample(order_id))
    assert res.status_code == 409
    body = res.json()
    assert body["retryable"] is False
    assert code in {b["code"] for b in body["blocked_by"] if b["rule"] == rule}


def test_zero_weight_order_is_invalid(real_client):
    res = real_client.post("/orders/route", json=sample("O0028"))
    assert res.status_code == 422


def test_duplicate_order_id_in_the_file_is_caught(real_client):
    assert real_client.post("/orders/route", json=sample("O0001", 0)).status_code == 201
    res = real_client.post("/orders/route", json=sample("O0001", 1))
    assert res.status_code == 409
    assert res.json()["error"] == "order_id_conflict"


def test_whole_file_as_one_batch(real_client):
    body = real_client.post("/orders/route-batch", json={"orders": sample_orders()}).json()
    assert body["summary"]["received"] == 30
    assert body["summary"]["invalid"] == 1
    assert body["summary"]["conflict"] == 1
    assigned = [r for r in body["results"] if r["status"] == "assigned"]
    assert len({r["driver"]["driver_id"] for r in assigned}) == len(assigned)
    assert len({r["truck"]["truck_id"] for r in assigned}) == len(assigned)
    assert all(r["driver_hours_after_trip"] <= 9 for r in assigned)
