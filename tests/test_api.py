"""HTTP behaviour: success, retries, unroutable orders, bad input, cancel and complete."""
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import order_payload


def route(client, **overrides):
    return client.post("/orders/route", json=order_payload(**overrides))


def driver(client, driver_id):
    return next(d for d in client.get("/drivers").json() if d["driver_id"] == driver_id)


def test_health(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["fleet"] == {"drivers": 5, "trucks": 6}


def test_route_success_has_everything_the_brief_asks_for(client):
    res = route(client)
    assert res.status_code == 201
    body = res.json()
    assert body["driver"]["driver_id"] == "D1"     # plain LMV driver, not the hazmat HMV one
    assert body["truck"]["truck_id"] == "T1"       # smallest truck for 300 kg
    assert body["status"] == "assigned"
    assert body["estimated_hours"] > 0.5
    assert body["distance_km"]["total"] > 0
    assert "T1" in body["reason"] and "D1" in body["reason"]
    assert body["replayed"] is False


def test_express_gets_best_rated_eligible_driver(client):
    # D4 (5.0) is off duty and D3 (4.9) would go over 9 hours, so D2 (4.8) is the best eligible.
    body = route(client, priority="express").json()
    assert body["driver"]["driver_id"] == "D2"


def test_priority_is_case_insensitive(client):
    assert route(client, priority=" EXPRESS ").status_code == 201


# ---------- retries (idempotency) ----------

def test_retry_returns_the_same_assignment_and_reserves_nothing_new(client):
    first = route(client)
    second = route(client)
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.headers["Idempotent-Replayed"] == "true"
    assert second.json()["replayed"] is True
    assert second.json()["driver"] == first.json()["driver"]
    assert second.json()["truck"] == first.json()["truck"]
    assert len(client.get("/assignments").json()) == 1
    busy = [d for d in client.get("/drivers").json() if d["current_order_id"]]
    assert [d["driver_id"] for d in busy] == ["D1"]


def test_same_order_id_with_different_details_is_a_conflict(client):
    route(client)
    res = route(client, weight_kg=500)
    assert res.status_code == 409
    assert res.json()["error"] == "order_id_conflict"


# ---------- orders that cannot be routed ----------

def test_too_heavy_for_every_truck(client):
    res = route(client, weight_kg=9000)
    assert res.status_code == 409
    body = res.json()
    assert body["status"] == "unroutable"
    assert body["retryable"] is False
    assert {b["name"] for b in body["blocked_by"]} == {"availability", "capacity"}
    assert "No truck at DEL" in body["message"]


def test_pickup_too_far_from_every_depot(client):
    res = route(client, pickup_lat=30.6)
    assert res.status_code == 409
    assert [b["rule"] for b in res.json()["blocked_by"]] == [8]


def test_busy_resources_make_it_retryable(client):
    assert route(client, order_id="H1", hazmat=True).json()["driver"]["driver_id"] == "D2"
    res = route(client, order_id="H2", hazmat=True)  # T3 and D2 are the only hazmat truck and driver
    assert res.status_code == 409
    assert res.json()["retryable"] is True
    assert "truck_busy" in {b["code"] for b in res.json()["blocked_by"]}


# ---------- bad input ----------

@pytest.mark.parametrize("overrides, field", [
    ({"weight_kg": 0}, "weight_kg"),
    ({"volume_m3": -1}, "volume_m3"),
    ({"weight_kg": "500"}, "weight_kg"),
    ({"priority": "urgent"}, "priority"),
    ({"pickup_lat": "abc"}, "pickup_lat"),
    ({"pickup_lat": 200}, "pickup_lat"),
    ({"drop_lon": None}, "drop_lon"),
    ({"hazmat": "yes"}, "hazmat"),
    ({"order_id": ""}, "order_id"),
    ({"hazmet": True}, "hazmet"),
])
def test_bad_input_gets_422_naming_the_field(client, overrides, field):
    res = route(client, **overrides)
    assert res.status_code == 422
    body = res.json()
    assert body["error"] == "validation_error"
    assert field in {d["field"] for d in body["details"]}


def test_missing_field_gets_422(client):
    payload = order_payload()
    del payload["hazmat"]
    res = client.post("/orders/route", json=payload)
    assert res.status_code == 422
    assert "hazmat" in {d["field"] for d in res.json()["details"]}


def test_malformed_json_gets_422(client):
    res = client.post("/orders/route", content=b"{not json", headers={"Content-Type": "application/json"})
    assert res.status_code == 422
    assert res.json()["error"] == "validation_error"


# ---------- cancel ----------

def test_cancel_frees_driver_and_truck(client):
    route(client)
    res = client.delete("/assignments/A1")
    assert res.status_code == 200
    assert res.json()["status"] == "cancelled"
    available_drivers = {d["driver_id"] for d in client.get("/drivers", params={"available": True}).json()}
    available_trucks = {t["truck_id"] for t in client.get("/trucks", params={"available": True}).json()}
    assert "D1" in available_drivers and "T1" in available_trucks


def test_cancel_twice_is_harmless_and_order_can_be_routed_again(client):
    route(client)
    client.delete("/assignments/A1")
    again = client.delete("/assignments/A1")
    assert again.status_code == 200
    assert again.json()["message"] == "Already cancelled."
    assert route(client).status_code == 201
    assert client.get("/assignments/A1").json()["status"] == "assigned"


def test_unknown_order_is_404(client):
    assert client.delete("/assignments/NOPE").status_code == 404
    assert client.get("/assignments/NOPE").status_code == 404
    assert client.post("/assignments/NOPE/complete").status_code == 404


# ---------- complete ----------

def test_complete_adds_trip_hours_once_and_frees_resources(client):
    est = route(client).json()["estimated_hours"]
    before = driver(client, "D1")["hours_driven_today"]
    res = client.post("/assignments/A1/complete")
    assert res.status_code == 200
    assert res.json()["status"] == "completed"
    after = driver(client, "D1")
    assert after["hours_driven_today"] == pytest.approx(before + est, abs=0.01)
    assert after["available"] is True
    client.post("/assignments/A1/complete")  # retry must not add the hours again
    assert driver(client, "D1")["hours_driven_today"] == after["hours_driven_today"]


def test_cannot_cancel_a_delivered_order(client):
    route(client)
    client.post("/assignments/A1/complete")
    res = client.delete("/assignments/A1")
    assert res.status_code == 409
    assert res.json()["error"] == "already_completed"


def test_cannot_complete_a_cancelled_order(client):
    route(client)
    client.delete("/assignments/A1")
    assert client.post("/assignments/A1/complete").status_code == 409


# ---------- listing ----------

def test_available_filters(client):
    drivers = {d["driver_id"] for d in client.get("/drivers", params={"available": True}).json()}
    trucks = {t["truck_id"] for t in client.get("/trucks", params={"available": True}).json()}
    assert "D4" not in drivers               # off duty
    assert "T5" not in trucks                # maintenance
    route(client)
    trucks_after = {t["truck_id"] for t in client.get("/trucks", params={"available": True}).json()}
    assert "T1" not in trucks_after          # now on order A1
    assert {t["truck_id"] for t in client.get("/trucks", params={"depot": "BOM"}).json()} == {"T6"}


def test_assignment_status_filter(client):
    route(client, order_id="A1")
    route(client, order_id="A2")
    client.post("/assignments/A1/complete")
    assert [a["order_id"] for a in client.get("/assignments", params={"status": "assigned"}).json()] == ["A2"]
    assert client.get("/assignments", params={"status": "bogus"}).status_code == 422


# ---------- restart ----------

def test_state_survives_a_restart(settings):
    with TestClient(create_app(settings)) as first:
        route(first)
    with TestClient(create_app(settings)) as second:
        assert second.get("/assignments/A1").json()["status"] == "assigned"
        assert "T1" not in {t["truck_id"] for t in second.get("/trucks", params={"available": True}).json()}
        assert route(second).status_code == 200  # a retry after restart is still recognised


def test_reset_on_start_begins_a_fresh_day(settings):
    with TestClient(create_app(settings)) as first:
        route(first)
    fresh = type(settings)(db_path=settings.db_path, data_dir=settings.data_dir, reset_on_start=True)
    with TestClient(create_app(fresh)) as second:
        assert second.get("/assignments").json() == []
