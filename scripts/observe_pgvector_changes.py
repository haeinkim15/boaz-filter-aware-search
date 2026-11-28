"""Measure B search observations using A's CSV, apply and restore functions.

Use an isolated experiment DB. No UPDATE or restoration SQL is implemented here.
Elapsed times start when A's apply function returns, not at a server timestamp.
"""
import argparse
import csv
from datetime import datetime, timezone
import importlib
import json
import os
from pathlib import Path
from time import perf_counter, sleep

import numpy as np
import psycopg

from scripts import generate_changes
from scripts.search_pgvector import PgvectorSearch, SearchFilters

INTEGER_FIELDS = ("product_id", "old_price", "new_price", "old_stock", "new_stock")
SCENARIOS = {"price_decrease", "price_increase", "out_of_stock", "restock"}


def read_scenarios(path):
    with path.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if not rows:
        raise ValueError("Scenario CSV is empty")
    seen = set()
    for row in rows:
        if row.get("scenario") not in SCENARIOS:
            raise ValueError("Use a CSV produced by scripts.generate_changes")
        for key in INTEGER_FIELDS:
            row[key] = int(row[key])
            minimum = 0 if "stock" in key else 1
            if not minimum <= row[key] <= 2**31 - 1:
                raise ValueError(f"Invalid {key}")
        if row["product_id"] in seen:
            raise ValueError("Duplicate scenario product ID")
        seen.add(row["product_id"])
    return rows


def observe_changes(reader, scenarios, csv_path, *, apply_fn, restore_fn, timeout=10):
    client = PgvectorSearch(reader)
    filters = SearchFilters(max_price=generate_changes.PRICE_THRESHOLD, in_stock=True)
    prepared = []
    for row in scenarios:
        pid = row["product_id"]
        current = reader.execute(
            "SELECT price,stock,embedding FROM products WHERE product_id=%s", (pid,)
        ).fetchone()
        if current is None or current[:2] != (row["old_price"], row["old_stock"]) or current[2] is None:
            raise ValueError(f"Scenario does not match the original vector product {pid}")
        vector = current[2].to_numpy() if hasattr(current[2], "to_numpy") else current[2]
        before = client.search(vector, filters, mode="exact")
        prepared.append((row, vector, pid in {hit["product_id"] for hit in before}))

    # A owns the actual mutation and recovery, including transaction handling.
    apply_fn(scenarios)
    applied_returned = perf_counter()
    records = []
    try:
        for row, vector, before_in_top_k in prepared:
            pid = row["product_id"]
            started = perf_counter()
            polls = 0
            while True:
                polls += 1
                state = reader.execute(
                    "SELECT price,stock FROM products WHERE product_id=%s", (pid,)
                ).fetchone()
                if state == (row["new_price"], row["new_stock"]):
                    state_ms = (perf_counter() - applied_returned) * 1000
                    break
                if perf_counter() - started >= timeout:
                    raise TimeoutError(f"Changed state not visible for product {pid}")
                sleep(0.01)
            expected_eligible = row["new_price"] <= generate_changes.PRICE_THRESHOLD and row["new_stock"] > 0
            exact = client.search(vector, filters, mode="exact")
            exact_checked_ms = (perf_counter() - applied_returned) * 1000
            ann = client.search(vector, filters, mode="ann", ef_search=100, iterative_scan="strict_order")
            exact_contains = pid in {hit["product_id"] for hit in exact}
            ann_contains = pid in {hit["product_id"] for hit in ann}
            if not expected_eligible and (exact_contains or ann_contains):
                raise ValueError(f"Search returned product {pid} violating its new filters")
            records.append({
                "product_id": pid, "scenario": row["scenario"], "polls": polls,
                "before_in_exact_top_k": before_in_top_k, "expected_eligible": expected_eligible,
                "after_in_exact_top_k": exact_contains, "after_in_ann_top_k": ann_contains,
                "status": "excluded" if not expected_eligible else ("included" if exact_contains else "outside_top_k"),
                "apply_return_to_state_observed_ms": state_ms,
                "apply_return_to_exact_search_checked_ms": exact_checked_ms,
            })
    finally:
        restore_fn(csv_path, apply=True)
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", required=True, type=Path, help="CSV from A's generate_changes dry run")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--apply", action="store_true", help="Apply via A, observe via B, and restore via A")
    parser.add_argument("--timeout", type=float, default=10)
    args = parser.parse_args()
    if not args.apply or args.timeout <= 0 or args.output.exists():
        parser.error("Use --apply, a positive timeout and a new output file")
    scenarios = read_scenarios(args.csv)
    value = os.environ.get("DATABASE_URL", "")
    if value.startswith("postgresql://"):
        value = "postgresql+psycopg://" + value[len("postgresql://"):]
    if not value.startswith("postgresql+psycopg://"):
        parser.error("Set DATABASE_URL to a PostgreSQL URL")
    # A uses SQLAlchemy while B uses psycopg; both address the same database.
    os.environ["DATABASE_URL"] = value
    dsn = "postgresql://" + value[len("postgresql+psycopg://"):]
    restore = importlib.import_module("scripts.restore_changes")
    with psycopg.connect(dsn, autocommit=True, connect_timeout=10) as reader:
        records = observe_changes(
            reader, scenarios, args.csv, apply_fn=generate_changes.apply_changes,
            restore_fn=restore.restore_changes, timeout=args.timeout,
        )
    times = [row["apply_return_to_exact_search_checked_ms"] for row in records]
    payload = {
        "protocol": "a_change_scenarios_v1", "created_at": datetime.now(timezone.utc).isoformat(),
        "scenario_csv": str(args.csv), "samples": len(records), "restored": True,
        "mutation_owner": "scripts.generate_changes.apply_changes",
        "restore_owner": "scripts.restore_changes.restore_changes",
        "definition": "A apply function returned -> separate B reader observes each state and completes its exact search",
        "limitations": "Sequential batch observations include time spent on earlier products. Not per-product commit latency. An eligible product can be outside Top-k because of ranking or ties.",
        "p50_ms": float(np.percentile(times, 50)), "p95_ms": float(np.percentile(times, 95)),
        "events_note": "A change and restoration events remain; no processed_at values are modified by B.",
        "records": records,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Saved {len(records)} B observations; restoration delegated to A: {args.output}")


if __name__ == "__main__":
    main()

