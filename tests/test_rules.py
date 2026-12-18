"""At least one case per hard rule, using the pure rule functions."""
import pytest

from app.domain import DEPOTS, haversine_km, plan_trip
from app.rules import check_pair
from tests.conftest import make_driver, make_order, make_truck


def codes(order, driver, truck, busy_drivers=frozenset(), busy_trucks=frozenset()) -> set[str]:
    trip = plan_trip(order, truck.depot)
    return {f.code for f in check_pair(order, driver, truck, trip, busy_drivers, busy_trucks)}


def test_haversine_one_degree_of_latitude():
    assert haversine_km(0, 0, 1, 0) == pytest.approx(111.195, abs=0.01)
    assert haversine_km(*DEPOTS["DEL"], *DEPOTS["DEL"]) == 0


def test_trip_estimate_follows_the_brief():
    order = make_order(pickup_lat=DEPOTS["DEL"][0], pickup_lon=DEPOTS["DEL"][1], drop_lat=29.6139, drop_lon=77.2090)
    trip = plan_trip(order, "DEL")
    assert trip.depot_to_pickup_km == 0
    assert trip.estimated_hours == pytest.approx(trip.pickup_to_drop_km / 40 + 0.5)


def test_good_pair_passes_every_rule():
    assert codes(make_order(), make_driver(), make_truck()) == set()


# Rule 1: truck available, driver on duty, neither already on an open order
def test_rule1_truck_in_maintenance():
    assert "truck_not_available" in codes(make_order(), make_driver(), make_truck(status="maintenance"))


def test_rule1_driver_off_duty():
    assert "driver_off_duty" in codes(make_order(), make_driver(on_duty=False), make_truck())


def test_rule1_busy_driver_and_truck():
    found = codes(make_order(), make_driver(), make_truck(), busy_drivers={"DX"}, busy_trucks={"TX"})
    assert {"driver_busy", "truck_busy"} <= found


# Rule 2: capacity
def test_rule2_too_heavy():
    assert "truck_weight_too_small" in codes(make_order(weight_kg=2001), make_driver(), make_truck())


def test_rule2_too_bulky():
    assert "truck_volume_too_small" in codes(make_order(volume_m3=12.5), make_driver(), make_truck())


def test_rule2_exact_fit_is_allowed():
    assert codes(make_order(weight_kg=2000, volume_m3=12.0), make_driver(), make_truck()) == set()


# Rule 3: refrigeration
def test_rule3_cold_goods_need_a_reefer():
    order = make_order(temp_controlled=True)
    assert "truck_not_refrigerated" in codes(order, make_driver(), make_truck(refrigerated=False))
    assert codes(order, make_driver(), make_truck(refrigerated=True)) == set()


# Rule 4: hazmat needs both an approved truck and a certified driver
def test_rule4_hazmat_truck_not_approved():
    order = make_order(hazmat=True)
    assert "truck_not_hazmat_approved" in codes(order, make_driver(), make_truck(hazmat_approved=False))


def test_rule4_hazmat_driver_not_certified():
    order = make_order(hazmat=True)
    assert "driver_not_hazmat_certified" in codes(order, make_driver(hazmat_certified=False), make_truck())


# Rule 5: GVW above 7,500 kg needs HMV
def test_rule5_heavy_truck_needs_hmv():
    heavy = make_truck(gvw_kg=12000)
    assert "driver_needs_hmv" in codes(make_order(), make_driver(licence_class="LMV"), heavy)
    assert codes(make_order(), make_driver(licence_class="HMV"), heavy) == set()


def test_rule5_exactly_7500_does_not_need_hmv():
    assert codes(make_order(), make_driver(licence_class="LMV"), make_truck(gvw_kg=7500)) == set()


# Rule 6: same depot
def test_rule6_driver_and_truck_at_different_depots():
    assert "different_depots" in codes(make_order(), make_driver(depot="BOM"), make_truck(depot="DEL"))


# Rule 7: 9 hour limit, estimate added to hours already driven
def test_rule7_hours_limit():
    lat, lon = DEPOTS["DEL"]
    order = make_order(pickup_lat=lat, pickup_lon=lon, drop_lat=lat, drop_lon=lon)  # 0 km, so 0.5 h handling
    assert codes(order, make_driver(hours_driven_today=8.5), make_truck()) == set()  # exactly 9.0 h
    assert "driver_hours_exceeded" in codes(order, make_driver(hours_driven_today=8.6), make_truck())


# Rule 8: pickup within 100 km of the depot
def test_rule8_pickup_too_far():
    far = make_order(pickup_lat=DEPOTS["DEL"][0] + 1.5, pickup_lon=DEPOTS["DEL"][1])  # about 167 km north
    assert "pickup_too_far" in codes(far, make_driver(hours_driven_today=0), make_truck())
