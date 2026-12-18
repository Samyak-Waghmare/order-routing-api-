"""The choice among valid pairs."""
from app.routing import find_valid_pairs
from app.scoring import choose_best, explain_choice
from tests.conftest import make_driver, make_order, make_truck

MINI = make_truck(truck_id="MINI", type="mini", capacity_kg=750, capacity_m3=4, gvw_kg=1800,
                  refrigerated=False, hazmat_approved=False)
LCV = make_truck(truck_id="LCV", type="lcv", capacity_kg=2000, capacity_m3=12, gvw_kg=4500,
                 refrigerated=False, hazmat_approved=False)
BIG = make_truck(truck_id="BIG", type="20ft", capacity_kg=7000, capacity_m3=38, gvw_kg=12000,
                 refrigerated=False, hazmat_approved=True)
REEFER = make_truck(truck_id="REEFER", type="reefer", capacity_kg=3000, capacity_m3=18, gvw_kg=7400,
                    refrigerated=True, hazmat_approved=False)
H14 = make_truck(truck_id="H14", type="14ft", capacity_kg=4000, capacity_m3=22, gvw_kg=7000,
                 refrigerated=False, hazmat_approved=True)

PLAIN = make_driver(driver_id="PLAIN", licence_class="LMV", hazmat_certified=False, hours_driven_today=2, rating=3.9)
HAZMAT = make_driver(driver_id="HAZ", licence_class="HMV", hazmat_certified=True, hours_driven_today=0, rating=4.9)
FRESH = make_driver(driver_id="FRESH", licence_class="LMV", hazmat_certified=False, hours_driven_today=0, rating=3.5)


def best(order, drivers, trucks):
    return choose_best(order, find_valid_pairs(order, drivers, trucks, set(), set()))


def test_small_parcel_gets_the_small_truck():
    pick = best(make_order(weight_kg=200, volume_m3=1), [PLAIN], [BIG, LCV, MINI])
    assert pick.truck.truck_id == "MINI"


def test_dry_goods_avoid_specialised_trucks():
    # 2,500 kg fits the reefer (3,000) and the 14ft (4,000). The reefer is smaller but its
    # refrigeration is the scarcer resource, so the 14ft wins.
    pick = best(make_order(weight_kg=2500, volume_m3=10), [PLAIN], [REEFER, H14])
    assert pick.truck.truck_id == "H14"


def test_standard_order_keeps_hazmat_driver_free():
    pick = best(make_order(), [HAZMAT, PLAIN], [MINI])
    assert pick.driver.driver_id == "PLAIN"


def test_standard_order_prefers_fresher_driver_among_equals():
    pick = best(make_order(), [PLAIN, FRESH], [MINI])
    assert pick.driver.driver_id == "FRESH"


def test_express_order_gets_the_highest_rated_driver():
    pick = best(make_order(priority="express"), [PLAIN, FRESH, HAZMAT], [MINI])
    assert pick.driver.driver_id == "HAZ"


def test_reason_mentions_the_pair_and_the_count():
    order = make_order()
    candidates = find_valid_pairs(order, [PLAIN, FRESH], [MINI, LCV], set(), set())
    chosen = choose_best(order, candidates)
    reason, score = explain_choice(order, chosen, len(candidates))
    assert "MINI" in reason and "FRESH" in reason and "Best of 4 valid pairs" in reason
    assert score["valid_pairs"] == 4
    assert score["truck_unused_features"] == []
