"""Choosing the best pair among the valid ones, and saying why.

The choice is lexicographic: compare pairs on the first criterion, use the next one
only to break a tie. A fixed order is easy to predict and easy to explain to a
dispatcher, which matters more here than squeezing out a weighted score.

Standard orders:
  1. plainest truck: fewest special features the order does not need
     (unused refrigeration costs 2, unused hazmat approval costs 1, because there are
     fewer refrigerated trucks than hazmat-approved ones and they cost more to run)
  2. smallest truck that fits (capacity_kg, then capacity_m3)
  3. driver with fewest qualifications the job does not need
     (hazmat certificate on a non-hazmat order, HMV licence on a truck that needs only LMV)
  4. driver with the fewest hours driven today (fresher driver, spreads the work)
  5. higher rating, then IDs so the result is always the same

Express orders put "highest-rated driver" first, then the same list.
"""
from dataclasses import dataclass

from app.domain import MAX_DRIVING_HOURS, Driver, Trip, Truck

REFRIGERATION_WASTE = 2
HAZMAT_TRUCK_WASTE = 1


@dataclass(frozen=True)
class Candidate:
    driver: Driver
    truck: Truck
    trip: Trip

    @property
    def hours_after(self) -> float:
        return self.driver.hours_driven_today + self.trip.estimated_hours


def unused_truck_features(order, truck: Truck) -> list[str]:
    unused = []
    if truck.refrigerated and not order.temp_controlled:
        unused.append("refrigeration")
    if truck.hazmat_approved and not order.hazmat:
        unused.append("hazmat approval")
    return unused


def truck_waste(order, truck: Truck) -> int:
    waste = 0
    if truck.refrigerated and not order.temp_controlled:
        waste += REFRIGERATION_WASTE
    if truck.hazmat_approved and not order.hazmat:
        waste += HAZMAT_TRUCK_WASTE
    return waste


def unused_driver_qualifications(order, driver: Driver, truck: Truck) -> list[str]:
    unused = []
    if driver.hazmat_certified and not order.hazmat:
        unused.append("hazmat certificate")
    if driver.licence_class == "HMV" and not truck.needs_hmv:
        unused.append("HMV licence")
    return unused


def sort_key(order, c: Candidate) -> tuple:
    """Lower is better."""
    truck_part = (truck_waste(order, c.truck), c.truck.capacity_kg, c.truck.capacity_m3)
    driver_part = (
        len(unused_driver_qualifications(order, c.driver, c.truck)),
        c.driver.hours_driven_today,
        -c.driver.rating,
    )
    ids = (c.driver.driver_id, c.truck.truck_id)
    if order.is_express:
        return (-c.driver.rating,) + truck_part + driver_part + ids
    return truck_part + driver_part + ids


def choose_best(order, candidates: list[Candidate]) -> Candidate:
    return min(candidates, key=lambda c: sort_key(order, c))


def _pct(part: float, whole: float) -> float:
    return round(100.0 * part / whole, 1) if whole else 0.0


def explain_choice(order, best: Candidate, valid_pairs: int) -> tuple[str, dict]:
    """A sentence a dispatcher can read, plus the numbers behind it."""
    truck, driver = best.truck, best.driver
    t_unused = unused_truck_features(order, truck)
    d_unused = unused_driver_qualifications(order, driver, truck)
    weight_pct = _pct(order.weight_kg, truck.capacity_kg)
    volume_pct = _pct(order.volume_m3, truck.capacity_m3)

    parts = []
    if order.is_express:
        parts.append(
            f"Express order, so the highest-rated eligible driver comes first: "
            f"{driver.driver_id} ({driver.name}, rating {driver.rating:g})."
        )
    if t_unused:
        parts.append(
            f"Truck {truck.truck_id} ({truck.type}) has {' and '.join(t_unused)} the order does not need; "
            f"no valid pair{' for this driver' if order.is_express else ''} had a plainer truck."
        )
    else:
        parts.append(
            f"Truck {truck.truck_id} ({truck.type}, {truck.capacity_kg:g} kg / {truck.capacity_m3:g} m3) is the "
            f"smallest suitable truck with no special equipment going unused."
        )
    parts.append(f"Load uses {weight_pct:g}% of its weight and {volume_pct:g}% of its volume.")
    if not order.is_express:
        if d_unused:
            parts.append(
                f"Driver {driver.driver_id} ({driver.name}) has a {' and '.join(d_unused)} this job does not need; "
                f"no driver without it was free for this truck."
            )
        else:
            parts.append(
                f"Driver {driver.driver_id} ({driver.name}) has no qualification this job does not need, "
                f"so scarcer HMV and hazmat drivers stay free."
            )
    parts.append(
        f"{driver.driver_id} has driven {driver.hours_driven_today:g} h today and will be at "
        f"{best.hours_after:.2f} h after this {best.trip.estimated_hours:.2f} h trip (limit {MAX_DRIVING_HOURS:g} h)."
    )
    parts.append(f"Best of {valid_pairs} valid pair{'s' if valid_pairs != 1 else ''}.")

    score = {
        "policy": "express: rating first" if order.is_express else "standard: plainest, smallest truck first",
        "valid_pairs": valid_pairs,
        "truck_unused_features": t_unused,
        "truck_weight_use_pct": weight_pct,
        "truck_volume_use_pct": volume_pct,
        "driver_unused_qualifications": d_unused,
        "driver_rating": driver.rating,
        "driver_hours_before": driver.hours_driven_today,
        "driver_hours_after": round(best.hours_after, 2),
    }
    return " ".join(parts), score
