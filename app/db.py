"""SQLite storage.

Why SQLite: state must survive a restart, and SQLite gives real transactions and
constraints with no extra server. Two things keep routing safe under load:

1. Every routing decision runs inside `BEGIN IMMEDIATE`, which takes the database
   write lock before we read the fleet. A second caller waits, then sees the first
   caller's reservation. This works across threads and across worker processes.
2. Partial unique indexes make a double booking impossible even if the code had a
   bug: at most one open assignment per driver, per truck, and one live
   (not cancelled) assignment per order_id.
"""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from app.domain import Driver, Truck

SCHEMA = """
CREATE TABLE IF NOT EXISTS drivers (
    driver_id          TEXT PRIMARY KEY,
    name               TEXT NOT NULL,
    licence_class      TEXT NOT NULL CHECK (licence_class IN ('LMV', 'HMV')),
    hazmat_certified   INTEGER NOT NULL CHECK (hazmat_certified IN (0, 1)),
    depot              TEXT NOT NULL,
    hours_driven_today REAL NOT NULL CHECK (hours_driven_today >= 0),
    on_duty            INTEGER NOT NULL CHECK (on_duty IN (0, 1)),
    rating             REAL NOT NULL CHECK (rating BETWEEN 1 AND 5)
);

CREATE TABLE IF NOT EXISTS trucks (
    truck_id        TEXT PRIMARY KEY,
    type            TEXT NOT NULL,
    capacity_kg     REAL NOT NULL CHECK (capacity_kg > 0),
    capacity_m3     REAL NOT NULL CHECK (capacity_m3 > 0),
    gvw_kg          REAL NOT NULL CHECK (gvw_kg > 0),
    refrigerated    INTEGER NOT NULL CHECK (refrigerated IN (0, 1)),
    hazmat_approved INTEGER NOT NULL CHECK (hazmat_approved IN (0, 1)),
    depot           TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('available', 'maintenance'))
);

CREATE TABLE IF NOT EXISTS assignments (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id        TEXT NOT NULL,
    request_hash    TEXT NOT NULL,
    driver_id       TEXT NOT NULL REFERENCES drivers (driver_id),
    truck_id        TEXT NOT NULL REFERENCES trucks (truck_id),
    depot           TEXT NOT NULL,
    estimated_hours REAL NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('assigned', 'completed', 'cancelled')),
    order_json      TEXT NOT NULL,
    details_json    TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    completed_at    TEXT,
    cancelled_at    TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_assignments_live_order
    ON assignments (order_id) WHERE status <> 'cancelled';
CREATE UNIQUE INDEX IF NOT EXISTS ux_assignments_open_driver
    ON assignments (driver_id) WHERE status = 'assigned';
CREATE UNIQUE INDEX IF NOT EXISTS ux_assignments_open_truck
    ON assignments (truck_id) WHERE status = 'assigned';
CREATE INDEX IF NOT EXISTS ix_assignments_order ON assignments (order_id, id);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path) -> sqlite3.Connection:
    # isolation_level=None: we issue BEGIN / COMMIT ourselves.
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def init_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
    finally:
        conn.close()


@contextmanager
def write_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


# ---------- fleet ----------

def _driver(row: sqlite3.Row) -> Driver:
    return Driver(
        driver_id=row["driver_id"], name=row["name"], licence_class=row["licence_class"],
        hazmat_certified=bool(row["hazmat_certified"]), depot=row["depot"],
        hours_driven_today=row["hours_driven_today"], on_duty=bool(row["on_duty"]), rating=row["rating"],
    )


def _truck(row: sqlite3.Row) -> Truck:
    return Truck(
        truck_id=row["truck_id"], type=row["type"], capacity_kg=row["capacity_kg"],
        capacity_m3=row["capacity_m3"], gvw_kg=row["gvw_kg"], refrigerated=bool(row["refrigerated"]),
        hazmat_approved=bool(row["hazmat_approved"]), depot=row["depot"], status=row["status"],
    )


def fetch_drivers(conn: sqlite3.Connection) -> list[Driver]:
    return [_driver(r) for r in conn.execute("SELECT * FROM drivers ORDER BY driver_id")]


def fetch_trucks(conn: sqlite3.Connection) -> list[Truck]:
    return [_truck(r) for r in conn.execute("SELECT * FROM trucks ORDER BY truck_id")]


def fleet_counts(conn: sqlite3.Connection) -> dict:
    return {
        "drivers": conn.execute("SELECT COUNT(*) FROM drivers").fetchone()[0],
        "trucks": conn.execute("SELECT COUNT(*) FROM trucks").fetchone()[0],
    }


def replace_fleet(conn: sqlite3.Connection, drivers: list[Driver], trucks: list[Truck]) -> None:
    """Start a fresh day: drop all assignments and load the fleet. Call inside a transaction."""
    conn.execute("DELETE FROM assignments")
    conn.execute("DELETE FROM drivers")
    conn.execute("DELETE FROM trucks")
    conn.executemany(
        "INSERT INTO drivers VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [(d.driver_id, d.name, d.licence_class, int(d.hazmat_certified), d.depot,
          d.hours_driven_today, int(d.on_duty), d.rating) for d in drivers],
    )
    conn.executemany(
        "INSERT INTO trucks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(t.truck_id, t.type, t.capacity_kg, t.capacity_m3, t.gvw_kg, int(t.refrigerated),
          int(t.hazmat_approved), t.depot, t.status) for t in trucks],
    )


def add_driver_hours(conn: sqlite3.Connection, driver_id: str, hours: float) -> None:
    conn.execute(
        "UPDATE drivers SET hours_driven_today = ROUND(hours_driven_today + ?, 4) WHERE driver_id = ?",
        (hours, driver_id),
    )


# ---------- assignments ----------

def open_assignments_by_resource(conn: sqlite3.Connection) -> tuple[dict[str, str], dict[str, str]]:
    """driver_id -> order_id and truck_id -> order_id for every open assignment."""
    drivers, trucks = {}, {}
    for row in conn.execute("SELECT order_id, driver_id, truck_id FROM assignments WHERE status = 'assigned'"):
        drivers[row["driver_id"]] = row["order_id"]
        trucks[row["truck_id"]] = row["order_id"]
    return drivers, trucks


def live_assignment(conn: sqlite3.Connection, order_id: str) -> sqlite3.Row | None:
    """The assigned or completed record for an order, if any."""
    return conn.execute(
        "SELECT * FROM assignments WHERE order_id = ? AND status <> 'cancelled'", (order_id,)
    ).fetchone()


def current_assignment(conn: sqlite3.Connection, order_id: str) -> sqlite3.Row | None:
    """The live record if there is one, else the most recent cancelled one."""
    return live_assignment(conn, order_id) or conn.execute(
        "SELECT * FROM assignments WHERE order_id = ? ORDER BY id DESC LIMIT 1", (order_id,)
    ).fetchone()


def list_assignments(conn: sqlite3.Connection, status: str | None = None) -> list[sqlite3.Row]:
    if status:
        return conn.execute("SELECT * FROM assignments WHERE status = ? ORDER BY id", (status,)).fetchall()
    return conn.execute("SELECT * FROM assignments ORDER BY id").fetchall()


def insert_assignment(
    conn: sqlite3.Connection, *, order_id: str, request_hash: str, driver_id: str, truck_id: str,
    depot: str, estimated_hours: float, order: dict, details: dict,
) -> sqlite3.Row:
    cur = conn.execute(
        """INSERT INTO assignments
           (order_id, request_hash, driver_id, truck_id, depot, estimated_hours, status,
            order_json, details_json, created_at)
           VALUES (?, ?, ?, ?, ?, ?, 'assigned', ?, ?, ?)""",
        (order_id, request_hash, driver_id, truck_id, depot, estimated_hours,
         json.dumps(order), json.dumps(details), utc_now()),
    )
    return conn.execute("SELECT * FROM assignments WHERE id = ?", (cur.lastrowid,)).fetchone()


def set_assignment_status(conn: sqlite3.Connection, assignment_id: int, status: str) -> sqlite3.Row:
    column = {"completed": "completed_at", "cancelled": "cancelled_at"}[status]
    conn.execute(
        f"UPDATE assignments SET status = ?, {column} = ? WHERE id = ?",
        (status, utc_now(), assignment_id),
    )
    return conn.execute("SELECT * FROM assignments WHERE id = ?", (assignment_id,)).fetchone()


# ---------- meta ----------

def set_meta(conn: sqlite3.Connection, key: str, value: dict) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        (key, json.dumps(value)),
    )


def get_meta(conn: sqlite3.Connection, key: str) -> dict | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else None
