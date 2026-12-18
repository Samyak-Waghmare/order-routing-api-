"""Routing service: the use cases behind the API, each in one database transaction."""
import json
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from app import db
from app.config import Settings
from app.domain import MAX_DRIVING_HOURS
from app.loader import load_drivers, load_trucks
from app.routing import explain_unroutable, find_valid_pairs
from app.schemas import Order, describe_validation_errors
from app.scoring import choose_best, explain_choice

log = logging.getLogger("order_routing")


class ServiceError(Exception):
    status_code = 400

    def __init__(self, code: str, message: str, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra

    def to_dict(self) -> dict:
        return {"error": self.code, "message": self.message, **self.extra}


class NotFoundError(ServiceError):
    status_code = 404


class ConflictError(ServiceError):
    status_code = 409


@dataclass
class RouteOutcome:
    status: str          # assigned | replayed | unroutable | conflict
    http_status: int
    body: dict


def assignment_view(row: sqlite3.Row) -> dict:
    details = json.loads(row["details_json"])
    return {
        "order_id": row["order_id"],
        "status": row["status"],
        "depot": row["depot"],
        "driver": details["driver"],
        "truck": details["truck"],
        "distance_km": details["distance_km"],
        "estimated_hours": details["estimated_hours"],
        "driver_hours_after_trip": details["driver_hours_after_trip"],
        "reason": details["reason"],
        "score": details["score"],
        "order": json.loads(row["order_json"]),
        "created_at": row["created_at"],
        "completed_at": row["completed_at"],
        "cancelled_at": row["cancelled_at"],
    }


def bootstrap(settings: Settings) -> dict:
    """Create the schema and load the fleet from CSV on first start (or when asked to reset).

    After the first load the database is the source of truth, so a restart keeps
    open assignments and the hours added by completed trips.
    """
    db.init_db(settings.db_path)
    conn = db.connect(settings.db_path)
    try:
        counts = db.fleet_counts(conn)
        if counts["drivers"] and counts["trucks"] and not settings.reset_on_start:
            log.info("fleet already in database (%s), CSV not reloaded", counts)
            return db.get_meta(conn, "load_report") or {}
        drivers, driver_report = load_drivers(settings.data_dir / "drivers.csv")
        trucks, truck_report = load_trucks(settings.data_dir / "trucks.csv")
        report = {"loaded_at": db.utc_now(), "files": [driver_report.to_dict(), truck_report.to_dict()]}
        with db.write_transaction(conn):
            db.replace_fleet(conn, drivers, trucks)
            db.set_meta(conn, "load_report", report)
        for file_report in (driver_report, truck_report):
            log.info("loaded %s: %d rows, %d rejected, %d warnings", file_report.file,
                     file_report.loaded, len(file_report.rejected), len(file_report.warnings))
            for rejected in file_report.rejected:
                log.warning("rejected %s line %s (%s): %s", file_report.file, rejected["line"],
                            rejected["id"], "; ".join(rejected["problems"]))
        return report
    finally:
        conn.close()


class RoutingService:
    def __init__(self, settings: Settings):
        self.settings = settings

    def _connect(self) -> sqlite3.Connection:
        return db.connect(self.settings.db_path)

    # ---------- routing ----------

    def route(self, order: Order) -> RouteOutcome:
        conn = self._connect()
        try:
            with db.write_transaction(conn):
                return self._route_locked(conn, order)
        finally:
            conn.close()

    def _route_locked(self, conn: sqlite3.Connection, order: Order) -> RouteOutcome:
        """Route one order. Caller must hold the write lock (BEGIN IMMEDIATE)."""
        fingerprint = order.fingerprint()
        existing = db.live_assignment(conn, order.order_id)
        if existing is not None:
            if existing["request_hash"] == fingerprint:
                log.info("order %s: retry, returning existing assignment", order.order_id)
                return RouteOutcome("replayed", 200, {**assignment_view(existing), "replayed": True})
            log.info("order %s: same id, different body", order.order_id)
            return RouteOutcome("conflict", 409, {
                "order_id": order.order_id,
                "error": "order_id_conflict",
                "message": (
                    f"Order {order.order_id} already has a {existing['status']} assignment with different "
                    f"details. Cancel it first, or use a new order_id."
                ),
            })

        drivers, trucks = db.fetch_drivers(conn), db.fetch_trucks(conn)
        busy_drivers, busy_trucks = (set(m) for m in db.open_assignments_by_resource(conn))
        candidates = find_valid_pairs(order, drivers, trucks, busy_drivers, busy_trucks)
        if not candidates:
            explanation = explain_unroutable(order, drivers, trucks, busy_drivers, busy_trucks)
            log.info("order %s: unroutable (%s)", order.order_id,
                     ", ".join(sorted({b["code"] for b in explanation["blocked_by"]})))
            return RouteOutcome("unroutable", 409, {
                "order_id": order.order_id, "status": "unroutable", "error": "unroutable", **explanation,
            })

        best = choose_best(order, candidates)
        reason, score = explain_choice(order, best, len(candidates))
        details = {
            "driver": best.driver.to_dict(),
            "truck": best.truck.to_dict(),
            "distance_km": best.trip.to_dict(),
            "estimated_hours": round(best.trip.estimated_hours, 2),
            "driver_hours_after_trip": round(best.hours_after, 2),
            "reason": reason,
            "score": score,
        }
        row = db.insert_assignment(
            conn, order_id=order.order_id, request_hash=fingerprint, driver_id=best.driver.driver_id,
            truck_id=best.truck.truck_id, depot=best.trip.depot, estimated_hours=best.trip.estimated_hours,
            order=order.model_dump(), details=details,
        )
        log.info("order %s: assigned driver %s truck %s (%d valid pairs)", order.order_id,
                 best.driver.driver_id, best.truck.truck_id, len(candidates))
        return RouteOutcome("assigned", 201, {**assignment_view(row), "replayed": False})

    def route_batch(self, items: list) -> dict:
        """Route many orders under one write lock.

        Processing order (the first order processed gets the best resources):
          1. express before standard: express is the promise we sold
          2. fewest valid pairs first: orders with few options are served before
             flexible orders can take those options away
          3. heavier first, then the order the caller sent them in
        Results come back in the caller's order. Bad items and duplicates are
        reported per item and do not stop the rest of the batch.
        """
        results: list[dict | None] = [None] * len(items)
        to_route: list[tuple[int, Order]] = []
        first_seen: dict[str, tuple[int, str]] = {}

        for index, raw in enumerate(items):
            order_id = raw.get("order_id") if isinstance(raw, dict) else None
            try:
                order = Order.model_validate(raw)
            except ValidationError as err:
                results[index] = {
                    "index": index, "order_id": order_id, "status": "invalid", "http_status": 422,
                    "error": "validation_error", "details": describe_validation_errors(err.errors()),
                }
                continue
            fingerprint = order.fingerprint()
            if order.order_id in first_seen:
                first_index, first_fingerprint = first_seen[order.order_id]
                same = fingerprint == first_fingerprint
                results[index] = {
                    "index": index, "order_id": order.order_id,
                    "status": "duplicate" if same else "conflict",
                    "http_status": 200 if same else 409,
                    "error": None if same else "order_id_conflict",
                    "message": (
                        f"Same order as item {first_index}; routed once."
                        if same else
                        f"order_id {order.order_id} appears at item {first_index} with different details."
                    ),
                }
                continue
            first_seen[order.order_id] = (index, fingerprint)
            to_route.append((index, order))

        processing_order: list[str] = []
        conn = self._connect()
        try:
            with db.write_transaction(conn):
                drivers, trucks = db.fetch_drivers(conn), db.fetch_trucks(conn)
                busy_drivers, busy_trucks = (set(m) for m in db.open_assignments_by_resource(conn))
                options = {
                    index: len(find_valid_pairs(order, drivers, trucks, busy_drivers, busy_trucks))
                    for index, order in to_route
                }
                to_route.sort(key=lambda item: (
                    0 if item[1].is_express else 1, options[item[0]], -item[1].weight_kg, item[0],
                ))
                for index, order in to_route:
                    outcome = self._route_locked(conn, order)
                    processing_order.append(order.order_id)
                    result = {
                        "index": index, **outcome.body, "status": outcome.status,
                        "http_status": outcome.http_status, "valid_pairs_at_start": options[index],
                    }
                    if outcome.status == "replayed":
                        result["assignment_status"] = outcome.body["status"]
                    results[index] = result
        finally:
            conn.close()

        summary: dict[str, int] = {"received": len(items)}
        for result in results:
            summary[result["status"]] = summary.get(result["status"], 0) + 1
        return {"summary": summary, "processing_order": processing_order, "results": results}

    # ---------- assignment lifecycle ----------

    def cancel(self, order_id: str) -> dict:
        """Cancel an open assignment and free its driver and truck. Repeating it is harmless."""
        conn = self._connect()
        try:
            with db.write_transaction(conn):
                row = db.current_assignment(conn, order_id)
                if row is None:
                    raise NotFoundError("assignment_not_found", f"No assignment for order {order_id}.")
                if row["status"] == "completed":
                    raise ConflictError("already_completed",
                                        f"Order {order_id} was already delivered and cannot be cancelled.")
                if row["status"] == "cancelled":
                    return {**assignment_view(row), "message": "Already cancelled."}
                row = db.set_assignment_status(conn, row["id"], "cancelled")
                log.info("order %s: cancelled, freed driver %s truck %s", order_id, row["driver_id"], row["truck_id"])
                return {**assignment_view(row), "message": "Cancelled. Driver and truck are free."}
        finally:
            conn.close()

    def complete(self, order_id: str) -> dict:
        """Mark delivered, free the truck and driver, add the trip hours to the driver.

        A repeated call returns the same record and does not add the hours twice.
        """
        conn = self._connect()
        try:
            with db.write_transaction(conn):
                row = db.current_assignment(conn, order_id)
                if row is None:
                    raise NotFoundError("assignment_not_found", f"No assignment for order {order_id}.")
                if row["status"] == "cancelled":
                    raise ConflictError("assignment_cancelled",
                                        f"The assignment for order {order_id} was cancelled; route it again first.")
                if row["status"] == "completed":
                    return {**assignment_view(row), "message": "Already completed."}
                db.add_driver_hours(conn, row["driver_id"], row["estimated_hours"])
                row = db.set_assignment_status(conn, row["id"], "completed")
                log.info("order %s: completed, %.2f h added to driver %s",
                         order_id, row["estimated_hours"], row["driver_id"])
                return {**assignment_view(row), "message": "Delivered. Truck and driver are free; trip hours added."}
        finally:
            conn.close()

    # ---------- reads ----------

    def get_assignment(self, order_id: str) -> dict:
        conn = self._connect()
        try:
            row = db.current_assignment(conn, order_id)
            if row is None:
                raise NotFoundError("assignment_not_found", f"No assignment for order {order_id}.")
            return assignment_view(row)
        finally:
            conn.close()

    def list_assignments(self, status: str | None) -> list[dict]:
        conn = self._connect()
        try:
            return [assignment_view(r) for r in db.list_assignments(conn, status)]
        finally:
            conn.close()

    def list_drivers(self, available_only: bool, depot: str | None) -> list[dict]:
        conn = self._connect()
        try:
            busy, _ = db.open_assignments_by_resource(conn)
            out = []
            for d in db.fetch_drivers(conn):
                hours_left = round(max(0.0, MAX_DRIVING_HOURS - d.hours_driven_today), 2)
                available = d.on_duty and d.driver_id not in busy and hours_left > 0
                if (available_only and not available) or (depot and d.depot != depot):
                    continue
                out.append({**d.to_dict(), "available": available, "hours_left": hours_left,
                            "current_order_id": busy.get(d.driver_id)})
            return out
        finally:
            conn.close()

    def list_trucks(self, available_only: bool, depot: str | None) -> list[dict]:
        conn = self._connect()
        try:
            _, busy = db.open_assignments_by_resource(conn)
            out = []
            for t in db.fetch_trucks(conn):
                available = t.status == "available" and t.truck_id not in busy
                if (available_only and not available) or (depot and t.depot != depot):
                    continue
                out.append({**t.to_dict(), "available": available, "current_order_id": busy.get(t.truck_id)})
            return out
        finally:
            conn.close()

    def health(self) -> dict:
        conn = self._connect()
        try:
            conn.execute("SELECT 1").fetchone()
            counts = db.fleet_counts(conn)
            open_count = conn.execute("SELECT COUNT(*) FROM assignments WHERE status = 'assigned'").fetchone()[0]
            report = db.get_meta(conn, "load_report") or {}
            files = report.get("files", [])
            return {
                "status": "ok",
                "database": "ok",
                "fleet": counts,
                "open_assignments": open_count,
                "data_load": {
                    "loaded_at": report.get("loaded_at"),
                    "rejected_rows": sum(len(f["rejected"]) for f in files),
                    "warnings": sum(len(f["warnings"]) for f in files),
                },
            }
        finally:
            conn.close()

    def data_quality(self) -> dict:
        conn = self._connect()
        try:
            return db.get_meta(conn, "load_report") or {}
        finally:
            conn.close()
