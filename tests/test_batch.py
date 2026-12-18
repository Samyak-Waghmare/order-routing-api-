from dataclasses import replace

from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import order_payload


def test_batch_processes_express_first_and_reports_each_item(client):
    orders = [
        order_payload(order_id="A1"),                           # standard
        order_payload(order_id="B1", priority="express"),       # express: processed first
        order_payload(order_id="C1", weight_kg=0),              # invalid
        order_payload(order_id="A1"),                           # exact duplicate of item 0
        order_payload(order_id="A1", weight_kg=600),            # same id, different details
    ]
    res = client.post("/orders/route-batch", json={"orders": orders})
    assert res.status_code == 200
    body = res.json()
    assert body["processing_order"] == ["B1", "A1"]
    results = body["results"]
    assert [r["status"] for r in results] == ["assigned", "assigned", "invalid", "duplicate", "conflict"]
    # B1 went first, so the express order got the best-rated driver and the small truck.
    assert results[1]["driver"]["driver_id"] == "D2" and results[1]["truck"]["truck_id"] == "T1"
    assert results[0]["truck"]["truck_id"] == "T2"
    assert results[2]["details"][0]["field"] == "weight_kg"
    assert body["summary"] == {"received": 5, "assigned": 2, "invalid": 1, "duplicate": 1, "conflict": 1}


def test_most_constrained_order_goes_first(client):
    orders = [order_payload(order_id="S1"), order_payload(order_id="H1", hazmat=True)]
    body = client.post("/orders/route-batch", json={"orders": orders}).json()
    assert body["processing_order"] == ["H1", "S1"]
    assert {r["status"] for r in body["results"]} == {"assigned"}


def test_batch_retry_is_idempotent(client):
    payload = {"orders": [order_payload(order_id="A1"), order_payload(order_id="A2")]}
    client.post("/orders/route-batch", json=payload)
    again = client.post("/orders/route-batch", json=payload).json()
    assert again["summary"] == {"received": 2, "replayed": 2}
    assert len(client.get("/assignments").json()) == 2


def test_empty_and_oversized_batches_are_rejected(settings):
    small = replace(settings, max_batch_size=2)
    with TestClient(create_app(small)) as client:
        assert client.post("/orders/route-batch", json={"orders": []}).status_code == 422
        res = client.post("/orders/route-batch", json={"orders": [order_payload(order_id=f"X{i}") for i in range(3)]})
        assert res.status_code == 422
        assert res.json()["error"] == "batch_too_large"
