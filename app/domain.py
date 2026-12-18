"""Fleet records, trip estimates and the business constants from the brief."""
import math
from dataclasses import asdict, dataclass

MAX_DRIVING_HOURS = 9.0
AVERAGE_SPEED_KMH = 40.0
HANDLING_HOURS = 0.5
MAX_PICKUP_DISTANCE_KM = 100.0
HMV_GVW_THRESHOLD_KG = 7500.0
EARTH_RADIUS_KM = 6371.0

DEPOTS: dict[str, tuple[float, float]] = {
    "DEL": (28.6139, 77.2090),
    "BOM": (19.0760, 72.8777),
    "BLR": (12.9716, 77.5946),
    "HYD": (17.3850, 78.4867),
}

LICENCE_CLASSES = {"LMV", "HMV"}
TRUCK_STATUSES = {"available", "maintenance"}
TRUCK_TYPES = {"mini", "lcv", "14ft", "20ft", "reefer", "reefer_hv"}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Straight-line distance over the Earth's surface, in kilometres."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


@dataclass(frozen=True)
class Driver:
    driver_id: str
    name: str
    licence_class: str
    hazmat_certified: bool
    depot: str
    hours_driven_today: float
    on_duty: bool
    rating: float

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Truck:
    truck_id: str
    type: str
    capacity_kg: float
    capacity_m3: float
    gvw_kg: float
    refrigerated: bool
    hazmat_approved: bool
    depot: str
    status: str

    @property
    def needs_hmv(self) -> bool:
        return self.gvw_kg > HMV_GVW_THRESHOLD_KG

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Trip:
    """The trip a driver from `depot` makes for one order."""

    depot: str
    depot_to_pickup_km: float
    pickup_to_drop_km: float

    @property
    def total_km(self) -> float:
        return self.depot_to_pickup_km + self.pickup_to_drop_km

    @property
    def estimated_hours(self) -> float:
        return self.total_km / AVERAGE_SPEED_KMH + HANDLING_HOURS

    def to_dict(self) -> dict:
        return {
            "depot_to_pickup": round(self.depot_to_pickup_km, 2),
            "pickup_to_drop": round(self.pickup_to_drop_km, 2),
            "total": round(self.total_km, 2),
        }


def plan_trip(order, depot: str) -> Trip:
    depot_lat, depot_lon = DEPOTS[depot]
    return Trip(
        depot=depot,
        depot_to_pickup_km=haversine_km(depot_lat, depot_lon, order.pickup_lat, order.pickup_lon),
        pickup_to_drop_km=haversine_km(order.pickup_lat, order.pickup_lon, order.drop_lat, order.drop_lon),
    )
