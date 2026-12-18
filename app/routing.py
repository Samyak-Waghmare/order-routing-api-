"""Finding valid pairs for an order, and explaining why there are none."""
from collections import defaultdict

from app.domain import DEPOTS, MAX_PICKUP_DISTANCE_KM, Driver, Trip, Truck, plan_trip
from app.rules import RULE_NAMES, check_pair, driver_failures, pair_failures, truck_failures
from app.scoring import Candidate

NEAR_MISS_LIMIT = 3


def trips_by_depot(order) -> dict[str, Trip]:
    return {depot: plan_trip(order, depot) for depot in DEPOTS}


def candidate_depots(order) -> dict[str, Trip]:
    """Depots whose pickup distance passes rule 8. Pairs only ever form inside one depot (rule 6)."""
    return {
        depot: trip
        for depot, trip in trips_by_depot(order).items()
        if trip.depot_to_pickup_km <= MAX_PICKUP_DISTANCE_KM
    }


def find_valid_pairs(
    order,
    drivers: list[Driver],
    trucks: list[Truck],
    busy_drivers: set[str],
    busy_trucks: set[str],
) -> list[Candidate]:
    valid = []
    for depot, trip in candidate_depots(order).items():
        depot_trucks = [t for t in trucks if t.depot == depot]
        depot_drivers = [d for d in drivers if d.depot == depot]
        for truck in depot_trucks:
            for driver in depot_drivers:
                if not check_pair(order, driver, truck, trip, busy_drivers, busy_trucks):
                    valid.append(Candidate(driver=driver, truck=truck, trip=trip))
    return valid


def _summarise(failures_by_entity: dict[str, list], total: int, noun: str, depot: str) -> list[dict]:
    """Group per-entity failures by rule code: how many it blocked, plus one example."""
    by_code: dict[str, list] = defaultdict(list)
    for failures in failures_by_entity.values():
        for f in failures:
            by_code[f.code].append(f)
    out = []
    for code, items in sorted(by_code.items(), key=lambda kv: (kv[1][0].rule, kv[0])):
        first = items[0]
        out.append({
            "rule": first.rule,
            "name": first.name,
            "code": code,
            "depot": depot,
            "blocked": f"{len(items)} of {total} {noun}",
            "example": first.detail,
        })
    return out


def explain_unroutable(
    order,
    drivers: list[Driver],
    trucks: list[Truck],
    busy_drivers: set[str],
    busy_trucks: set[str],
) -> dict:
    """Build the body returned when no pair passes every rule."""
    depots = candidate_depots(order)
    if not depots:
        nearest_depot, nearest_trip = min(trips_by_depot(order).items(), key=lambda kv: kv[1].depot_to_pickup_km)
        return {
            "message": "The pickup is too far from every depot.",
            "retryable": False,
            "blocked_by": [{
                "rule": 8,
                "name": RULE_NAMES[8],
                "code": "pickup_too_far",
                "depot": nearest_depot,
                "blocked": "all depots",
                "example": (
                    f"Pickup is {nearest_trip.depot_to_pickup_km:.1f} km from the nearest depot ({nearest_depot}); "
                    f"the limit is {MAX_PICKUP_DISTANCE_KM:g} km."
                ),
            }],
            "near_misses": [],
        }

    blocked_by: list[dict] = []
    messages: list[str] = []
    near_misses: list[tuple[int, dict]] = []

    for depot, trip in depots.items():
        depot_trucks = [t for t in trucks if t.depot == depot]
        depot_drivers = [d for d in drivers if d.depot == depot]
        truck_fail = {t.truck_id: truck_failures(order, t, busy_trucks) for t in depot_trucks}
        driver_fail = {d.driver_id: driver_failures(order, d, trip, busy_drivers) for d in depot_drivers}
        ok_trucks = [t for t in depot_trucks if not truck_fail[t.truck_id]]
        ok_drivers = [d for d in depot_drivers if not driver_fail[d.driver_id]]

        if not depot_trucks or not depot_drivers:
            messages.append(f"{depot} has no {'trucks' if not depot_trucks else 'drivers'} on record.")
        elif not ok_trucks:
            messages.append(f"No truck at {depot} passes the truck rules.")
            blocked_by += _summarise(truck_fail, len(depot_trucks), "trucks", depot)
        elif not ok_drivers:
            messages.append(f"No driver at {depot} passes the driver rules.")
            blocked_by += _summarise(driver_fail, len(depot_drivers), "drivers", depot)
        else:
            messages.append(f"{depot} has suitable trucks and drivers, but no combination of them is allowed.")
            pair_fail = {
                f"{d.driver_id}+{t.truck_id}": pair_failures(d, t, trip) for t in ok_trucks for d in ok_drivers
            }
            blocked_by += _summarise(pair_fail, len(pair_fail), "pairs", depot)

        for truck in depot_trucks:
            for driver in depot_drivers:
                failures = check_pair(order, driver, truck, trip, busy_drivers, busy_trucks)
                near_misses.append((len(failures), {
                    "driver_id": driver.driver_id,
                    "truck_id": truck.truck_id,
                    "fails": [f.to_dict() for f in failures],
                }))

    near_misses.sort(key=lambda item: (item[0], item[1]["driver_id"], item[1]["truck_id"]))
    retryable = bool(find_valid_pairs(order, drivers, trucks, set(), set()))
    if retryable:
        messages.append("It would fit if busy drivers or trucks were free, so it is worth retrying later.")
    return {
        "message": " ".join(messages),
        "retryable": retryable,
        "blocked_by": blocked_by,
        "near_misses": [item for _, item in near_misses[:NEAR_MISS_LIMIT]],
    }
