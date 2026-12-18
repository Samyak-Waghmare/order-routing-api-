"""The eight hard rules from the brief. Pure functions, no I/O.

Checks are split by what they look at (the truck alone, the driver alone, the pair),
so that when an order cannot be routed we can say which side blocked it.
"""
from dataclasses import dataclass

from app.domain import (
    HMV_GVW_THRESHOLD_KG,
    MAX_DRIVING_HOURS,
    MAX_PICKUP_DISTANCE_KM,
    Driver,
    Trip,
    Truck,
)

RULE_NAMES = {
    1: "availability",
    2: "capacity",
    3: "refrigeration",
    4: "hazmat",
    5: "licence",
    6: "same_depot",
    7: "driver_hours",
    8: "pickup_distance",
}

# Float tolerance so that a trip landing exactly on 9.0 hours is allowed.
EPSILON = 1e-9


@dataclass(frozen=True)
class RuleFailure:
    rule: int
    code: str
    detail: str

    @property
    def name(self) -> str:
        return RULE_NAMES[self.rule]

    def to_dict(self) -> dict:
        return {"rule": self.rule, "name": self.name, "code": self.code, "detail": self.detail}


def truck_failures(order, truck: Truck, busy_trucks: set[str]) -> list[RuleFailure]:
    """Rules 1 to 4, truck side."""
    out = []
    if truck.status != "available":
        out.append(RuleFailure(1, "truck_not_available", f"Truck {truck.truck_id} is in {truck.status}."))
    if truck.truck_id in busy_trucks:
        out.append(RuleFailure(1, "truck_busy", f"Truck {truck.truck_id} is already on another open order."))
    if truck.capacity_kg < order.weight_kg:
        out.append(RuleFailure(
            2, "truck_weight_too_small",
            f"Truck {truck.truck_id} carries {truck.capacity_kg:g} kg; the order weighs {order.weight_kg:g} kg.",
        ))
    if truck.capacity_m3 < order.volume_m3:
        out.append(RuleFailure(
            2, "truck_volume_too_small",
            f"Truck {truck.truck_id} holds {truck.capacity_m3:g} m3; the order is {order.volume_m3:g} m3.",
        ))
    if order.temp_controlled and not truck.refrigerated:
        out.append(RuleFailure(3, "truck_not_refrigerated", f"Truck {truck.truck_id} is not refrigerated."))
    if order.hazmat and not truck.hazmat_approved:
        out.append(RuleFailure(4, "truck_not_hazmat_approved", f"Truck {truck.truck_id} is not hazmat approved."))
    return out


def driver_failures(order, driver: Driver, trip: Trip, busy_drivers: set[str]) -> list[RuleFailure]:
    """Rules 1, 4 and 7, driver side. `trip` must start at the driver's depot."""
    out = []
    if not driver.on_duty:
        out.append(RuleFailure(1, "driver_off_duty", f"Driver {driver.driver_id} is not on duty."))
    if driver.driver_id in busy_drivers:
        out.append(RuleFailure(1, "driver_busy", f"Driver {driver.driver_id} is already on another open order."))
    if order.hazmat and not driver.hazmat_certified:
        out.append(RuleFailure(4, "driver_not_hazmat_certified", f"Driver {driver.driver_id} is not hazmat certified."))
    hours_after = driver.hours_driven_today + trip.estimated_hours
    if hours_after > MAX_DRIVING_HOURS + EPSILON:
        out.append(RuleFailure(
            7, "driver_hours_exceeded",
            f"Driver {driver.driver_id} has driven {driver.hours_driven_today:g} h; this {trip.estimated_hours:.2f} h "
            f"trip would take them to {hours_after:.2f} h (limit {MAX_DRIVING_HOURS:g} h).",
        ))
    return out


def pair_failures(driver: Driver, truck: Truck, trip: Trip) -> list[RuleFailure]:
    """Rules 5, 6 and 8: things that depend on the combination or on the depot."""
    out = []
    if truck.needs_hmv and driver.licence_class != "HMV":
        out.append(RuleFailure(
            5, "driver_needs_hmv",
            f"Truck {truck.truck_id} is {truck.gvw_kg:g} kg GVW (over {HMV_GVW_THRESHOLD_KG:g} kg) "
            f"and driver {driver.driver_id} holds only {driver.licence_class}.",
        ))
    if driver.depot != truck.depot:
        out.append(RuleFailure(
            6, "different_depots",
            f"Driver {driver.driver_id} is at {driver.depot}; truck {truck.truck_id} is at {truck.depot}.",
        ))
    if trip.depot_to_pickup_km > MAX_PICKUP_DISTANCE_KM + EPSILON:
        out.append(RuleFailure(
            8, "pickup_too_far",
            f"Pickup is {trip.depot_to_pickup_km:.1f} km from {trip.depot} (limit {MAX_PICKUP_DISTANCE_KM:g} km).",
        ))
    return out


def check_pair(
    order,
    driver: Driver,
    truck: Truck,
    trip: Trip,
    busy_drivers: set[str] = frozenset(),
    busy_trucks: set[str] = frozenset(),
) -> list[RuleFailure]:
    """Every rule failure for one driver + truck pair. Empty list means the pair is valid.

    `trip` is planned from the truck's depot (where the pair would start).
    """
    return (
        truck_failures(order, truck, busy_trucks)
        + driver_failures(order, driver, trip, busy_drivers)
        + pair_failures(driver, truck, trip)
    )
