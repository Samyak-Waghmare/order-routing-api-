"""Send data/orders.csv to a running API as one batch and print what happened.

    python scripts/route_sample_orders.py
    python scripts/route_sample_orders.py --url http://127.0.0.1:8000 --file data/orders.csv

Values are converted only when they are clean (numbers, true/false). Anything
else is sent as it is, so the API's own validation reports it.
"""
import argparse
import csv
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

TEXT_FIELDS = {"order_id", "customer", "priority"}


def convert(row: dict) -> dict:
    order = {}
    for key, raw in row.items():
        value = (raw or "").strip()
        if value == "":
            continue  # let the API report the missing field
        if key in TEXT_FIELDS:
            order[key] = value
        elif value.lower() in ("true", "false"):
            order[key] = value.lower() == "true"
        else:
            try:
                order[key] = float(value)
            except ValueError:
                order[key] = value
    return order


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--file", default=str(Path(__file__).resolve().parent.parent / "data" / "orders.csv"))
    args = parser.parse_args()

    with open(args.file, newline="", encoding="utf-8-sig") as fh:
        orders = [convert(row) for row in csv.DictReader(fh)]

    request = urllib.request.Request(
        f"{args.url.rstrip('/')}/orders/route-batch",
        data=json.dumps({"orders": orders}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.load(response)
    except urllib.error.HTTPError as err:
        print(f"API returned {err.code}: {err.read().decode()}", file=sys.stderr)
        return 1
    except urllib.error.URLError as err:
        print(f"Could not reach {args.url}: {err.reason}. Is the API running?", file=sys.stderr)
        return 1

    print(f"{'#':>3}  {'order':<7} {'status':<11} {'driver':<6} {'truck':<6} {'hours':>5}  note")
    for r in body["results"]:
        driver = r.get("driver", {}).get("driver_id", "")
        truck = r.get("truck", {}).get("truck_id", "")
        hours = f"{r['estimated_hours']:.2f}" if "estimated_hours" in r else ""
        if r["status"] in ("assigned", "replayed"):
            note = f"{r['truck']['type']}, driver at {r['driver_hours_after_trip']} h after trip"
        elif r["status"] == "invalid":
            note = "; ".join(f"{d['field']}: {d['problem']}" for d in r["details"])
        elif r["status"] == "unroutable":
            rules = sorted({f"rule {b['rule']} {b['name']}" for b in r["blocked_by"]})
            note = ("retry later: " if r["retryable"] else "never: ") + ", ".join(rules)
        else:
            note = r.get("message", "")
        print(f"{r['index']:>3}  {str(r.get('order_id')):<7} {r['status']:<11} {driver:<6} {truck:<6} {hours:>5}  {note}")
    print()
    print("summary:", json.dumps(body["summary"]))
    print("processing order:", ", ".join(body["processing_order"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
