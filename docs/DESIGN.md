# Order Routing API: Design Document

**Author:** Samyak Waghmare
**Repository:** https://github.com/Samyak-Waghmare/order-routing-api-

This document explains how the service is built and why. For setup, example calls and the data findings, see the [README](../README.md). The original problem statement is in [ASSIGNMENT.md](../ASSIGNMENT.md).

## 1. Problem

A delivery company has drivers and trucks at four depots (Delhi, Mumbai, Bengaluru, Hyderabad). Orders arrive through an API. For each order the service must:

- pick one **driver + truck** pair that passes eight hard rules (availability, capacity, refrigeration, hazmat, licence, same depot, 9 hour driving limit, pickup within 100 km of the depot),
- choose the **best** pair when several are valid, and say why,
- explain clearly which rules blocked an order when no pair is valid,
- stay correct when calls are retried, arrive at the same time, carry bad input, or the service restarts.

## 2. Goals and non-goals

**Goals**

- Correct rules, with every rule covered by a test.
- A choice between valid pairs that a dispatcher can predict and check by hand.
- Never double-book a driver or truck, even under concurrent requests.
- Safe retries: the same request twice must not reserve twice.
- Clear, consistent error responses.
- State that survives a restart.

**Non-goals** (kept out to stay within the 4 to 6 hour scope)

- Road distances, traffic or time windows. The brief asks for straight-line (haversine) distance.
- Authentication, a web UI, fleet editing endpoints.
- Globally optimal assignment across many orders (see section 13).

## 3. Technology choices

| Choice | Why |
|---|---|
| Python 3.12 + FastAPI | Fast to build, request validation through Pydantic, automatic OpenAPI docs at `/docs` |
| Pydantic v2 (strict types) | Rejects wrong types instead of guessing (`"500"` is not a number, `"yes"` is not a boolean) |
| SQLite (standard library) | Real transactions, constraints and indexes with no extra server; state survives restarts |
| pytest | One command runs every test |
| Docker + GitHub Actions | Same runtime everywhere; every push is tested and the image is built and health-checked |

## 4. Architecture

```mermaid
flowchart LR
    C[Client] -->|HTTP + JSON| API["main.py<br/>routes, status codes, errors"]
    API --> SV["service.py<br/>use cases, transactions"]
    SV --> RT["routing.py<br/>candidate pairs, why-not report"]
    RT --> RU["rules.py<br/>8 hard rules"]
    SV --> SC["scoring.py<br/>best pair + reason"]
    SV --> DB[("SQLite<br/>db.py")]
    CSV["data/drivers.csv<br/>data/trucks.csv"] --> LD["loader.py<br/>per-row checks"]
    LD -->|first start or reset| DB
```

The code is layered so that each part can be tested on its own:

| Module | Responsibility | Depends on |
|---|---|---|
| `domain.py` | `Driver`, `Truck`, `Trip` records, constants from the brief, haversine | nothing |
| `rules.py` | The eight hard rules as pure functions | `domain` |
| `scoring.py` | Ranking valid pairs and writing the reason text | `domain` |
| `routing.py` | Building candidate pairs; explaining why none are valid | `rules`, `scoring` |
| `schemas.py` | Request validation (`Order`, batch body) | Pydantic |
| `loader.py` | Reading the CSV files without trusting them | `domain` |
| `db.py` | Schema, locking, queries | `sqlite3` |
| `service.py` | Use cases: route, batch, cancel, complete, listings | all of the above |
| `main.py` | HTTP layer only: routes, status codes, error bodies | `service` |

`rules.py`, `scoring.py` and `routing.py` do no I/O. They take records in and return results, which keeps the business logic easy to unit test.

## 5. Data model

```mermaid
erDiagram
    DRIVERS ||--o{ ASSIGNMENTS : "is given"
    TRUCKS ||--o{ ASSIGNMENTS : "is given"
    DRIVERS {
        text driver_id PK
        text name
        text licence_class "LMV or HMV"
        int hazmat_certified
        text depot
        real hours_driven_today ">= 0"
        int on_duty
        real rating "1 to 5"
    }
    TRUCKS {
        text truck_id PK
        text type
        real capacity_kg "> 0"
        real capacity_m3 "> 0"
        real gvw_kg "> 0"
        int refrigerated
        int hazmat_approved
        text depot
        text status "available or maintenance"
    }
    ASSIGNMENTS {
        int id PK
        text order_id
        text request_hash "SHA-256 of the order body"
        text driver_id FK
        text truck_id FK
        text depot
        real estimated_hours
        text status "assigned, completed or cancelled"
        text order_json
        text details_json "driver, truck, distance, reason, score"
        text created_at
        text completed_at
        text cancelled_at
    }
```

A fourth table, `meta`, stores the CSV load report so it is still available after a restart.

**Key constraints** (these do the real safety work):

| Index | Guarantee |
|---|---|
| `UNIQUE (order_id) WHERE status <> 'cancelled'` | One live assignment per order, so a retry can never create a second one |
| `UNIQUE (driver_id) WHERE status = 'assigned'` | A driver is on at most one open order |
| `UNIQUE (truck_id) WHERE status = 'assigned'` | A truck is on at most one open order |

"Busy" is not stored on the driver or truck. It is worked out from open assignments, so cancelling or completing can never leave a truck stuck as busy.

## 6. Routing algorithm

For one order:

1. **Candidate depots.** Compute the haversine distance from each depot to the pickup. Keep depots within 100 km (rule 8). If none, stop: the order is unroutable.
2. **Trip estimate per depot.** `hours = (depot to pickup + pickup to drop) / 40 + 0.5`.
3. **Enumerate pairs** of drivers and trucks from the same candidate depot (rule 6).
4. **Check every hard rule** for each pair. The checks are split by what they look at:
   - truck side: rules 1 to 4 (status, busy, capacity, refrigeration, hazmat approval),
   - driver side: rules 1, 4 and 7 (on duty, busy, hazmat certificate, hours),
   - pair side: rules 5, 6 and 8 (HMV licence for GVW above 7,500 kg, same depot, pickup distance).
5. **Choose the best** valid pair (section 7) and insert the assignment.

**Cost.** For each candidate depot it checks `trucks × drivers` pairs, which is about 8 × 8 = 64 pairs with this data, each in constant time. The depots are hundreds of kilometres apart, so in practice only one depot is ever within 100 km of a pickup.

**Boundaries.** Exactly 9.0 hours, exactly 100 km and a GVW of exactly 7,500 kg are all allowed, because the brief says "must not go over", "within" and "above".

## 7. Choosing the best pair

Valid pairs are compared **in a fixed order**. The next criterion is used only to break a tie.

**Standard orders**

| Step | Prefer | Reason |
|---|---|---|
| 1 | Plainest truck: fewest unused special features (unused refrigeration costs 2, unused hazmat approval costs 1) | Each depot has only 2 refrigerated and 3 hazmat-approved trucks. Keep them for orders that need them |
| 2 | Smallest truck that fits (`capacity_kg`, then `capacity_m3`) | Do not use a 20ft truck for a small parcel |
| 3 | Driver with fewest unneeded qualifications (hazmat certificate, HMV licence) | Those drivers are the only ones who can take hazmat and heavy-truck work |
| 4 | Fewest hours driven today | Safer, and it spreads the work |
| 5 | Higher rating, then IDs | Same input always gives the same answer |

**Express orders** put the highest-rated eligible driver first, then the same list. The brief asks to give express orders the best available driver, and here that outweighs keeping a certified driver in reserve.

**Why a fixed order instead of a weighted score.** A fixed order is predictable and easy to check by hand, and the response can say exactly which point decided. A weighted score would need tuning data that does not exist and would be harder to explain to a dispatcher.

Every successful response includes a `reason` sentence and a `score` object (unused features, load percentage, driver hours before and after, number of valid pairs).

## 8. Explaining an unroutable order

When no pair is valid the service returns **409** with:

- `blocked_by`: failures grouped by rule, with a count (for example "8 of 8 trucks") and one concrete example. It reports the side that actually blocks the order:
  - if no truck passes the truck rules, it lists truck problems,
  - otherwise, if no driver passes the driver rules, it lists driver problems,
  - otherwise it lists the pair rules (for example, the only trucks that fit need HMV and no free driver has it).
- `near_misses`: the three pairs that failed the fewest rules, which is what a dispatcher would look at first.
- `retryable`: the rules are run again as if no driver or truck were busy. If a pair would then be valid, the order is only blocked by current assignments, so retrying later can work. Otherwise the fleet can never carry it (too heavy, too far, no certified driver at that depot).

## 9. Assignment lifecycle

```mermaid
stateDiagram-v2
    [*] --> assigned: route order
    assigned --> completed: complete
    assigned --> cancelled: cancel
    cancelled --> [*]: order can be routed again
    completed --> [*]
```

| Call | From `assigned` | From `completed` | From `cancelled` |
|---|---|---|---|
| Complete | Frees driver and truck, adds the trip hours to the driver, 200 | Returns the same record, hours **not** added again, 200 | 409 |
| Cancel | Frees driver and truck, 200 | 409 (already delivered) | Returns the same record, 200 |

Both operations are safe to repeat, because a client that times out will retry.

## 10. Reliability design

### 10.1 Idempotent routing (retries)

`order_id` is the idempotency key, and the stored `request_hash` (SHA-256 of the validated order) tells a retry apart from a different order that reuses the ID.

| Existing record for the `order_id` | Same body | Different body |
|---|---|---|
| none | route, **201** | route, **201** |
| assigned or completed | return it, **200**, header `Idempotent-Replayed: true` | **409** `order_id_conflict` |
| only cancelled | route again, **201** | route again, **201** |

Unroutable results are not stored, so a retry re-evaluates the order against the current fleet.

### 10.2 Concurrent requests

```mermaid
sequenceDiagram
    participant A as Caller A
    participant B as Caller B
    participant S as Service
    participant D as SQLite
    A->>S: route order 1
    B->>S: route order 2
    S->>D: BEGIN IMMEDIATE for A (gets the write lock)
    S->>D: BEGIN IMMEDIATE for B (waits)
    S->>D: for A, read free fleet, insert assignment, COMMIT
    S->>D: for B, lock granted, read fleet including the A reservation
    S->>D: for B, pick a different pair, COMMIT
```

- The whole decision (read the free fleet, choose, insert) runs inside one `BEGIN IMMEDIATE` transaction, so the read and the write cannot be split by another caller.
- The lock lives in the database file, so this also holds across several worker processes, not only threads.
- The partial unique indexes from section 5 are a second line of defence: a double booking would fail at insert time and roll back.
- WAL mode lets reads (listings, health) continue while a write is in progress.

A test starts 8 threads at the same moment against a fleet of 3 pairs. Exactly 3 are assigned, all different, and the other 5 get `unroutable` with `retryable: true`.

### 10.3 Batches

`POST /orders/route-batch` routes many orders under **one** write lock, in this order:

1. express before standard,
2. fewest valid pairs first (most constrained first), so a flexible order cannot take the only pair a constrained order could use,
3. heavier first, then the caller's order.

Each item is validated on its own. Invalid items, duplicates inside the batch and ID conflicts are reported per item and do not stop the others. Results are returned in the caller's order, with `processing_order` listed separately.

### 10.4 Restart

All state is in the SQLite file. On first start the fleet is loaded from CSV. After that the database is the source of truth, so open assignments, completed trips (with the hours they added) and idempotency records all survive a restart. A request that was mid-transaction when the process died is rolled back, and the client's retry is handled normally. `ROUTING_RESET_ON_START=true` starts a new day from the CSV files.

## 11. Input validation and data quality

**API input.** All order fields are required except `customer`, and unknown fields are rejected so typos are caught. `hazmat` and `temp_controlled` have no default on purpose: guessing `false` for a forgotten hazmat flag could put dangerous goods on an unapproved truck. Weight and volume must be above zero, coordinates must be in range, and numbers and booleans must be real JSON types. Every validation error returns **422** with a list of `{field, problem}`.

**CSV files.** The loader checks every row on its own and never half-loads one:

- blank values, unparseable numbers or booleans, out-of-range values (unknown depot, rating outside 1 to 5, negative hours, non-positive capacity, GVW below payload): row rejected with its line number and reasons,
- the same ID twice with identical values: loaded once, with a warning,
- the same ID twice with different values: all copies rejected, because there is no way to know which is right,
- suspicious but usable values (a `reefer` type with `refrigerated=false`): loaded, with a warning,
- a missing column: start-up stops with a clear error.

The load report is available at `GET /data-quality` and summarised in `GET /health`.

## 12. API design

| Method and path | Success | Errors |
|---|---|---|
| `GET /health` | 200 | |
| `GET /data-quality` | 200 | |
| `GET /drivers`, `GET /trucks` (`?available=true&depot=DEL`) | 200 | 422 bad filter |
| `POST /orders/route` | 201 new, 200 retry | 409 unroutable or ID conflict, 422 invalid |
| `POST /orders/route-batch` | 200 with per-item status | 422 empty, too large or malformed body |
| `GET /assignments` (`?status=`), `GET /assignments/{order_id}` | 200 | 404, 422 |
| `DELETE /assignments/{order_id}` | 200 | 404, 409 already delivered |
| `POST /assignments/{order_id}/complete` | 200 | 404, 409 cancelled |

Every error has the same shape: `{"error": "<code>", "message": "<text>", ...details}`. An unroutable order uses 409 because the request is valid (so not 422), the server is not at fault (so not 5xx), and the client must not mistake it for success (so not 2xx).

## 13. Testing and delivery

- **73 automated tests**, run with `pytest`: every hard rule and its boundaries, the scoring choices, the API status codes and bodies, retries, cancel and complete flows (including repeats), batches, concurrent callers, the database refusing a double booking, every kind of bad CSV row, and each awkward row in the sample orders.
- **Docker**: a slim Python 3.12 image running as a non-root user, with a health check and a volume for the database.
- **CI** (GitHub Actions): on every push, run the tests, then build the Docker image, start it and check `/health`.

## 14. Trade-offs and future work

| Decision | Trade-off | With more time |
|---|---|---|
| Greedy, one order at a time | Simple and explainable, but not globally optimal for a batch | Min-cost matching across all orders and pairs |
| Haversine distance, no return leg | Follows the brief, but underestimates real driving | A routing API for distance and time; count the drive back |
| Estimated hours added on completion | No actual times are available | Record actual trip time from the driver app; reset hours per shift |
| SQLite with one write lock | Correct and simple; writes are serialised | PostgreSQL or MySQL with `SELECT ... FOR UPDATE SKIP LOCKED` for several servers |
| `order_id` as the idempotency key | A very late retry after a cancel would route the order again | An `Idempotency-Key` header with an expiry |
| No authentication or metrics | Out of scope for the assignment | API keys, rate limits, request IDs, JSON logs, Prometheus metrics |
