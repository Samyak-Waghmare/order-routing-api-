# Order Routing API

A small web service that takes a delivery order and picks the best valid **driver + truck** pair from the fleet in `data/`, or explains clearly which rules blocked it.

Built with Python 3.12, FastAPI and SQLite. The brief is in [ASSIGNMENT.md](ASSIGNMENT.md), the data format is in [docs/DATA_DICTIONARY.md](docs/DATA_DICTIONARY.md), and the design document (architecture, data model, algorithm and trade-offs) is in [docs/DESIGN.md](docs/DESIGN.md).

## Contents

1. [Run it](#run-it)
2. [Endpoints and examples](#endpoints-and-examples)
3. [Routing rules](#routing-rules)
4. [Scoring rule: choosing the best pair](#scoring-rule-choosing-the-best-pair)
5. [Real-world behaviour (Part C)](#real-world-behaviour-part-c)
6. [What I found in the data](#what-i-found-in-the-data)
7. [Assumptions](#assumptions)
8. [Tests](#tests)
9. [Project layout](#project-layout)
10. [What I would do next](#what-i-would-do-next)

## Run it

### Locally

```bash
python -m venv .venv        # on Windows you can also use: py -3.12 -m venv .venv
# Windows: .venv\Scripts\activate      macOS / Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload
```

The API is then on `http://127.0.0.1:8000`, with interactive docs at `http://127.0.0.1:8000/docs`.

To send the whole sample file `data/orders.csv` as one batch and see a table of results (with the server running):

```bash
python scripts/route_sample_orders.py --url http://127.0.0.1:8000
```

### With Docker

```bash
docker compose up --build
```

The SQLite database lives on a named volume, so assignments survive a container restart.

### Configuration

| Variable | Default | Meaning |
|---|---|---|
| `ROUTING_DB_PATH` | `var/routing.db` | SQLite database file |
| `ROUTING_DATA_DIR` | `data` | Folder with `drivers.csv` and `trucks.csv` |
| `ROUTING_RESET_ON_START` | `false` | `true` wipes assignments and reloads the fleet from CSV (start of a new day) |
| `ROUTING_MAX_BATCH` | `200` | Largest batch accepted by `/orders/route-batch` |

## Endpoints and examples

On Windows PowerShell use `curl.exe` (plain `curl` is an alias for `Invoke-WebRequest` there).

| Method and path | Purpose | Success |
|---|---|---|
| `GET /health` | Service and database are up; fleet size; CSV load summary | 200 |
| `GET /data-quality` | Every CSV row that was rejected or flagged at load time | 200 |
| `GET /drivers?available=true&depot=DEL` | Drivers, optionally only those free to take an order now | 200 |
| `GET /trucks?available=true&depot=DEL` | Trucks, same filters | 200 |
| `POST /orders/route` | Route one order | 201 (new), 200 (retry) |
| `POST /orders/route-batch` | Route a list of orders in one call | 200 |
| `GET /assignments?status=assigned` | List assignments (`assigned`, `completed`, `cancelled`) | 200 |
| `GET /assignments/{order_id}` | One assignment | 200 |
| `DELETE /assignments/{order_id}` | Cancel, freeing the driver and truck | 200 |
| `POST /assignments/{order_id}/complete` | Mark delivered, free both, add trip hours to the driver | 200 |

### Status codes

| Code | When |
|---|---|
| 201 | A new driver and truck were reserved |
| 200 | Read, cancel, complete, or a retry of an order that is already assigned (header `Idempotent-Replayed: true`) |
| 404 | No assignment for that `order_id` |
| 409 | The order is valid but **no pair passes the rules** (`"error": "unroutable"`), or the `order_id` is already used with different details (`order_id_conflict`), or an illegal state change such as cancelling a delivered order |
| 422 | The input is invalid. The body lists every bad field |
| 500 | A bug on our side. The transaction is rolled back, so nothing is half-saved |

Why 409 for an unroutable order: the request itself is fine (so not 422), it is not our fault (so not 5xx), and the caller must not mistake it for success (so not 2xx). It conflicts with the current state of the fleet. The body has a `retryable` flag to say whether waiting could help.

Every error body has the same shape: `{"error": "<code>", "message": "<text>", ...details}`.

### Route one order

```bash
curl -X POST http://127.0.0.1:8000/orders/route \
  -H "Content-Type: application/json" \
  -d '{"order_id": "O0004", "customer": "Customer 10",
       "pickup_lat": 28.3951, "pickup_lon": 77.4211, "drop_lat": 28.657, "drop_lon": 77.9122,
       "weight_kg": 943, "volume_m3": 5.4, "temp_controlled": false, "hazmat": false,
       "priority": "standard"}'
```

`201 Created` (shortened):

```json
{
  "order_id": "O0004",
  "status": "assigned",
  "depot": "DEL",
  "driver": {"driver_id": "D005", "name": "Anil Reddy", "licence_class": "LMV", "hazmat_certified": false, "hours_driven_today": 1.5, "rating": 4.3},
  "truck": {"truck_id": "T003", "type": "lcv", "capacity_kg": 2000.0, "capacity_m3": 12.0, "gvw_kg": 4500.0},
  "distance_km": {"depot_to_pickup": 31.96, "pickup_to_drop": 56.12, "total": 88.09},
  "estimated_hours": 2.7,
  "driver_hours_after_trip": 4.2,
  "reason": "Truck T003 (lcv, 2000 kg / 12 m3) is the smallest suitable truck with no special equipment going unused. Load uses 47.1% of its weight and 45% of its volume. Driver D005 (Anil Reddy) has no qualification this job does not need, so scarcer HMV and hazmat drivers stay free. D005 has driven 1.5 h today and will be at 4.20 h after this 2.70 h trip (limit 9 h). Best of 19 valid pairs.",
  "score": {"policy": "standard: plainest, smallest truck first", "valid_pairs": 19, "truck_weight_use_pct": 47.1, "driver_hours_after": 4.2},
  "replayed": false
}
```

Sending the same request again returns `200` with the same driver and truck, `"replayed": true` and the header `Idempotent-Replayed: true`. Nothing new is reserved.

### An order that cannot be routed

```bash
curl -X POST http://127.0.0.1:8000/orders/route -H "Content-Type: application/json" \
  -d '{"order_id": "O0026", "pickup_lat": 28.61, "pickup_lon": 77.21, "drop_lat": 28.7, "drop_lon": 77.1,
       "weight_kg": 9000, "volume_m3": 30, "temp_controlled": false, "hazmat": false, "priority": "standard"}'
```

`409 Conflict` (shortened):

```json
{
  "order_id": "O0026",
  "status": "unroutable",
  "error": "unroutable",
  "message": "No truck at DEL passes the truck rules.",
  "retryable": false,
  "blocked_by": [
    {"rule": 1, "name": "availability", "code": "truck_not_available", "depot": "DEL", "blocked": "1 of 8 trucks", "example": "Truck T004 is in maintenance."},
    {"rule": 2, "name": "capacity", "code": "truck_weight_too_small", "depot": "DEL", "blocked": "8 of 8 trucks", "example": "Truck T001 carries 750 kg; the order weighs 9000 kg."}
  ],
  "near_misses": [
    {"driver_id": "D009", "truck_id": "T006", "fails": [{"rule": 2, "code": "truck_weight_too_small", "detail": "Truck T006 carries 7000 kg; the order weighs 9000 kg."}]}
  ]
}
```

- `blocked_by` groups the failures by rule, says how many trucks, drivers or pairs each rule blocked, and gives one concrete example.
- `near_misses` lists the pairs that failed the fewest rules, which is what a dispatcher would look at to unblock the order.
- `retryable` is `true` when the order would fit if busy drivers or trucks were free, so retrying after a delivery could work. It is `false` when the fleet can never carry it.

### Bad input

```bash
curl -X POST http://127.0.0.1:8000/orders/route -H "Content-Type: application/json" \
  -d '{"order_id": "X1", "pickup_lat": "abc", "pickup_lon": 77.21, "drop_lat": 28.7, "drop_lon": 77.1,
       "weight_kg": 0, "volume_m3": 1, "temp_controlled": false, "priority": "urgent"}'
```

`422 Unprocessable Entity`:

```json
{
  "error": "validation_error",
  "message": "The request is not valid. See details for each field.",
  "details": [
    {"field": "pickup_lat", "problem": "Input should be a valid number", "type": "float_type"},
    {"field": "weight_kg", "problem": "Input should be greater than 0", "type": "greater_than"},
    {"field": "hazmat", "problem": "Field required", "type": "missing"},
    {"field": "priority", "problem": "Input should be 'express' or 'standard'", "type": "literal_error"}
  ]
}
```

### Route a batch

```bash
curl -X POST http://127.0.0.1:8000/orders/route-batch -H "Content-Type: application/json" \
  -d '{"orders": [ {...order...}, {...order...} ]}'
```

`200 OK` with one result per item, **in the order you sent them**, plus the order they were processed in:

```json
{
  "summary": {"received": 30, "assigned": 16, "unroutable": 12, "invalid": 1, "conflict": 1},
  "processing_order": ["O0027", "O0019", "O0021", "..."],
  "results": [
    {"index": 0, "order_id": "O0001", "status": "assigned", "http_status": 201, "driver": {...}, "truck": {...}, "reason": "..."},
    {"index": 27, "order_id": "O0028", "status": "invalid", "http_status": 422, "details": [...]},
    {"index": 29, "order_id": "O0001", "status": "conflict", "http_status": 409, "message": "order_id O0001 appears at item 0 with different details."}
  ]
}
```

Item statuses: `assigned`, `replayed` (already assigned earlier), `unroutable`, `invalid`, `duplicate` (same order twice in one batch, routed once), `conflict`. One bad item never fails the whole batch.

### Cancel and complete

```bash
curl -X DELETE http://127.0.0.1:8000/assignments/O0004
curl -X POST   http://127.0.0.1:8000/assignments/O0004/complete
```

- Cancel frees the driver and truck. Cancelling again returns `200` with `"message": "Already cancelled."`. Cancelling a delivered order is `409`.
- Complete frees both and adds the trip's estimated hours to the driver. Completing again returns the same record and does **not** add the hours twice. Completing a cancelled order is `409`.
- After a cancel, the same `order_id` can be routed again.

## Routing rules

All eight hard rules from the brief are in [app/rules.py](app/rules.py) as pure functions, split by what they look at:

| # | Rule | Where |
|---|---|---|
| 1 | Truck `available`, driver `on_duty`, neither on another open order | truck side and driver side |
| 2 | `capacity_kg >= weight_kg` and `capacity_m3 >= volume_m3` | truck side |
| 3 | `temp_controlled` needs `refrigerated` | truck side |
| 4 | `hazmat` needs a `hazmat_approved` truck **and** a `hazmat_certified` driver | both sides |
| 5 | Truck `gvw_kg` above 7,500 kg needs an `HMV` driver | pair |
| 6 | Driver and truck at the same depot | pair |
| 7 | `hours_driven_today + (depot to pickup + pickup to drop) / 40 + 0.5 <= 9` | driver side |
| 8 | Pickup within 100 km of the depot | pair (depot) |

Distances use the haversine formula with an Earth radius of 6,371 km. Orders do not name a depot, so the service considers every depot within 100 km of the pickup (rule 8) and only pairs a driver and truck from that same depot (rule 6). With these four depots at most one depot is ever in range, but the code does not assume that.

Splitting the checks by side is what makes the "why not" answer useful: if no truck passes the truck rules, the response talks about trucks, not about 64 failed pairs.

## Scoring rule: choosing the best pair

Among the valid pairs, the service compares on the first point below and only uses the next one to break a tie ([app/scoring.py](app/scoring.py)).

**Standard orders**

1. **Plainest truck.** Fewest special features the order does not need. Unused refrigeration counts 2, unused hazmat approval counts 1. Each depot has 2 refrigerated trucks and 3 hazmat-approved ones, and reefers cost more to run, so they are the last thing to spend on dry goods.
2. **Smallest truck that fits** (by `capacity_kg`, then `capacity_m3`). Do not send a 20ft truck for a 200 kg parcel.
3. **Driver with fewest unneeded qualifications.** A hazmat certificate on a non-hazmat order, or an HMV licence for a truck an LMV driver can drive. Those drivers are the only ones who can take hazmat and heavy-truck jobs, so keep them free.
4. **Fewest hours driven today.** A fresher driver is safer and it spreads the work.
5. Higher rating, then driver and truck IDs, so the answer is always the same for the same input.

**Express orders** put **highest-rated eligible driver** first, then the same list. The brief asks to give express orders the best available driver, and for an express order that matters more than keeping a certified driver in reserve.

Why a fixed order and not a weighted score: a dispatcher can predict it and check it by hand, and the `reason` text can say exactly which point decided. A weighted score needs tuning I have no data for, and gives answers that are hard to explain.

Example from the sample data: order O0008 (1,404 kg, dry) gets refrigerated truck T007 in the full batch run. That looks wrong at first, but the batch had already used the lcv for an express order, the other lcv is in maintenance and the 14ft went to a hazmat order. The reason text says this: "no valid pair had a plainer truck".

## Real-world behaviour (Part C)

### Repeated calls (retry after a timeout)

`order_id` is the idempotency key. The service also stores a SHA-256 fingerprint of the order body.

| The order already has... | Same body | Different body |
|---|---|---|
| no assignment | route it, `201` | route it, `201` |
| an open or completed assignment | return that assignment, `200`, `replayed: true` | `409 order_id_conflict`, nothing changes |
| only a cancelled assignment | route it again, `201` | route it again, `201` |

So a retry never reserves a second driver and truck. This is enforced twice: by the code, and by a unique index in the database that allows only one non-cancelled assignment per `order_id`.

An unroutable order is not stored. A retry re-evaluates it, because a truck may have been freed in the meantime.

### Two requests at once

Each routing decision runs inside one SQLite `BEGIN IMMEDIATE` transaction, which takes the database write lock **before** reading which drivers and trucks are free. A second request waits for the lock (up to 30 seconds), then sees the first one's reservation and picks something else. Because the lock is in the database file, this also works with several worker processes, not only threads.

As a safety net, partial unique indexes allow at most one open assignment per driver and per truck. Even a bug in the selection code cannot double-book: the insert would fail and the transaction would roll back.

`tests/test_concurrency.py` starts 8 threads at the same moment against a fleet of 3 pairs. Exactly 3 get assigned, all different, and the other 5 get a clean `unroutable` with `retryable: true`.

The cost is that routing is serialised. A decision only reads a few dozen fleet rows, so the lock is held briefly, which is fine for a dispatch service. See [what I would do next](#what-i-would-do-next) for the multi-server version.

### Batch order

The first order processed gets the best resources, so the batch is sorted before routing:

1. **Express before standard.** That is the promise sold to the customer.
2. **Fewest valid pairs first.** An order with one possible pair (say, hazmat at a depot with one certified driver) goes before a flexible order that could have taken that pair and had plenty of other options. This is the "most constrained first" rule.
3. **Heavier first**, then the order the caller sent.

The whole batch runs under one write lock, so the counts used for sorting stay true while it runs. Results come back in the caller's order, plus `processing_order`.

This is greedy, one order at a time. It does not guarantee the most orders served overall; see next steps.

### Bad input

Every field is required except `customer`, and unknown fields are rejected (so a typo like `hazmet` is caught, not ignored). `temp_controlled` and `hazmat` have no default on purpose: if a caller forgets the hazmat flag, guessing `false` could put hazardous goods on an unapproved truck.

| Input | Result |
|---|---|
| weight or volume zero or negative | 422, `weight_kg: Input should be greater than 0` |
| missing field | 422, `hazmat: Field required` |
| unknown priority | 422. `EXPRESS` and ` express ` are accepted and normalised |
| malformed location (`"abc"`, `200`, `null`) | 422, latitude must be -90 to 90, longitude -180 to 180 |
| number sent as a string (`"500"`), boolean as `"yes"` | 422. Numbers and booleans must be real JSON types, nothing is guessed |
| broken JSON | 422 |
| batch with more than 200 orders, or none | 422 |

### Data you do not trust

The CSV loader ([app/loader.py](app/loader.py)) checks every row on its own:

- Blank values, numbers that do not parse, booleans other than `true`/`false`: row rejected.
- Out-of-range values (unknown depot or licence, rating outside 1 to 5, negative hours, zero capacity, GVW lower than the payload capacity, unknown truck status): row rejected.
- The same ID twice with identical values: loaded once, with a warning.
- The same ID twice with different values: **every copy is rejected**, because there is no way to know which one is right, and a wrong driver or truck record is worse than a missing one.
- Suspicious but usable (truck type says `reefer` but `refrigerated` is `false`): loaded, the explicit flag wins, with a warning.
- Whitespace and letter case are cleaned up (`" hmv "` becomes `HMV`).
- A missing column stops the start-up with a clear error, because the file is not what we think it is.

Rejected rows are logged with file, line number, ID and every problem found. The full report is at `GET /data-quality` and the counts are in `GET /health`. The two real fleet files load with no rejections.

Orders come in through the API, so they get the API validation above. See the next section for what is wrong in `orders.csv`.

### Restart

State lives in the SQLite file, not in memory. On the first start the fleet is loaded from CSV. After that **the database is the source of truth** (as the data dictionary allows), so a restart keeps:

- open assignments (their drivers and trucks stay busy),
- completed trips and the hours they added to drivers,
- the idempotency records, so a retry that arrives after a restart is still recognised.

What is lost: only a request that was in the middle of its transaction when the process died. SQLite rolls it back, the caller gets no response, retries, and is routed normally. I think that is acceptable.

To start a new day with the CSV values again, set `ROUTING_RESET_ON_START=true` for one start.

## What I found in the data

`orders.csv`:

- **O0001 appears twice** with different contents (a 2,704 kg cold order in Mumbai, then a 300 kg order in Delhi). The second one gets `409 order_id_conflict`.
- **O0028** has weight and volume of 0: rejected as invalid (422).
- **O0026** weighs 9,000 kg. The biggest truck carries 7,000 kg: never routable.
- **O0020** is 39.7 m3. Its weight fits a 20ft truck but the biggest truck holds 38 m3: never routable. This one is easy to miss if you only check weight.
- **O0027** needs refrigeration and hazmat in Mumbai. Only a `reefer_hv` can carry it, and **no driver in Mumbai is hazmat-certified**, so no hazmat order picked up near Mumbai can ever be served. That is a staffing gap to raise with the business, not just a bad row.
- **O0029** picks up in Hyderabad and drops in Delhi, about 1,250 km. By the brief's formula that is over 31 hours of driving: never routable.
- The drop points of **O0005** and **O0006** appear to be west of the Mumbai coastline, in the sea. Straight-line distance cannot notice this. A real service would check addresses against a map.

`drivers.csv` and `trucks.csv`:

- D001 and D002 are off duty. D002 is off duty but has already driven 3 hours today.
- Driver names are not unique (for example "Pradeep Kumar" is D001 and D012, "Sunil Singh" is D009 and D020). The code only ever uses IDs.
- T004 and T011 are in maintenance.
- The reefer trucks have a GVW of 7,400 kg, just under the 7,500 kg line, so an LMV driver can take them.

The data also tells you less than you might expect: `hours_driven_today` has no date (is it really today?), trucks have no current location (I assume they are at their depot), and orders have no depot, time window or deadline.

## Assumptions

- A trip starts at the pair's depot. The hours estimate is exactly the brief's formula; the drive back to the depot is not counted.
- Exactly 9.0 hours is allowed ("must not go over 9 hours"). Exactly 100 km to pickup is allowed. A truck of exactly 7,500 kg GVW does not need HMV ("above 7,500 kg").
- A driver can hold an open assignment for only one order at a time, the same as a truck.
- On completion the driver gets the **estimated** hours, because the API is not given the actual time.
- Truck `status` in the data is only `available` or `maintenance`. "Busy" is worked out from open assignments rather than written onto the truck, so cancelling or completing can never leave a truck stuck as busy.
- A driver with no hours left is shown as not available in `GET /drivers?available=true`, even if on duty.
- Hours never reset by themselves, because the data has no dates. A new day is a restart with `ROUTING_RESET_ON_START=true`.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

73 tests, about 5 seconds:

| File | Covers |
|---|---|
| `test_rules.py` | At least one case per hard rule, plus edge values (exact capacity, exactly 9 h, exactly 7,500 kg GVW) and the haversine formula |
| `test_scoring.py` | Small parcel gets small truck, dry goods avoid the reefer, hazmat driver kept free, express gets the best driver, fresher driver wins a tie |
| `test_api.py` | Success body, retry and conflict, unroutable answers, 12 kinds of bad input, cancel and complete flows (including repeats), filters, state after a restart, reset |
| `test_batch.py` | Express first, most constrained first, invalid and duplicate items, batch retry, size limits |
| `test_concurrency.py` | 8 parallel callers never share a driver or truck; the database itself refuses a double booking |
| `test_loader.py` | Every kind of bad CSV row, duplicate handling, warnings, missing column |
| `test_sample_data.py` | Each awkward row in `orders.csv`, and the whole file as one batch |

CI (`.github/workflows/ci.yml`) runs the tests, then builds the Docker image and checks that `/health` answers.

## Project layout

```
app/
  main.py      HTTP routes, status codes, error bodies
  service.py   use cases (route, batch, cancel, complete), one transaction each
  routing.py   finds valid pairs, explains why there are none
  rules.py     the eight hard rules, pure functions
  scoring.py   picks the best valid pair and writes the reason
  domain.py    Driver, Truck, Trip, constants, haversine
  schemas.py   request validation
  loader.py    CSV loading with per-row checks
  db.py        SQLite schema, locking, queries
  config.py    environment settings
data/          starting fleet and sample orders (from the brief)
scripts/       sample data generator (from the brief) and a batch demo
tests/
```

## What I would do next

- **Better batches.** Replace the greedy loop with a min-cost matching over all orders and pairs, so one order's choice cannot block another order that had no alternative.
- **Real roads.** Use a routing or distance API for distance and time instead of straight lines, count the drive back to the depot, and check that drop points are reachable.
- **Real hours.** Record actual trip hours from the driver app at delivery, and reset hours per day with shift start and end times.
- **Several servers.** Move to PostgreSQL or MySQL, select free trucks with `SELECT ... FOR UPDATE SKIP LOCKED`, and keep the "one open assignment per truck" guarantee as a unique constraint (in MySQL via a generated column, since it has no partial indexes). Add migrations.
- **Idempotency keys.** Accept an `Idempotency-Key` header with an expiry. Today a very late retry that arrives after the order was cancelled would route it again.
- **Operations.** API keys, rate limits, request IDs, JSON logs, Prometheus metrics (routes per minute, unroutable rate by rule, lock wait time), and scheduled backups of the database file.

Things I chose not to do: a web UI, authentication and an admin endpoint to edit the fleet. They are useful, but they are outside the 4 to 6 hours the brief asks for and do not change the routing logic.
