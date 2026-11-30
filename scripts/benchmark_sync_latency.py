from time import perf_counter, sleep
from concurrent.futures import ThreadPoolExecutor

from scripts.generate_changes import apply_changes
import csv
import numpy as np

import argparse
import os
from pathlib import Path

import psycopg
from qdrant_client import QdrantClient

from scripts.observe_pgvector_changes import read_scenarios


# PostgreSQL 연결
def get_pg_connection():
    dsn = os.environ["DATABASE_URL"]

    dsn = dsn.replace(
        "postgresql+psycopg://",
        "postgresql://",
        1,
    )

    return psycopg.connect(dsn, autocommit=True)


# Qdrant 연결
def get_qdrant_client():
    return QdrantClient(
        url=os.environ.get(
            "QDRANT_URL",
            "http://127.0.0.1:6333",
        ),
        timeout=10,
    )


# PostgreSQL 상품 상태 조회
def get_pg_state(conn, product_id):
    row = conn.execute(
        """
        SELECT price, stock
        FROM products
        WHERE product_id = %s
        """,
        (product_id,),
    ).fetchone()

    return tuple(row) if row else None


# Qdrant 상품 상태 조회
def get_qdrant_state(client, collection, product_id):
    points = client.retrieve(
        collection_name=collection,
        ids=[product_id],
        with_payload=True,
        with_vectors=False,
    )

    if not points:
        return None

    payload = points[0].payload

    return payload["price"], payload["stock"]


# 실험 전 초기 상태 검증
def check_initial_state(conn, client, collection, scenarios):
    matched = 0

    for row in scenarios:
        product_id = row["product_id"]

        expected = (
            row["old_price"],
            row["old_stock"],
        )

        pg_state = get_pg_state(conn, product_id)

        qdrant_state = get_qdrant_state(
            client, collection, product_id
        )

        if pg_state != expected or qdrant_state != expected:
            raise ValueError(
                f"Initial state mismatch: {product_id}, "
                f"expected={expected}, "
                f"pg={pg_state}, "
                f"qdrant={qdrant_state}"
            )

        matched += 1

    print(
        f"Initial state matched: "
        f"{matched}/{len(scenarios)}"
    )



def wait_for_state(
    getter,
    expected,
    started,
    timeout=10,
    interval=0.01,
):
    polls = 0

    while True:
        polls += 1
        current = getter()

        elapsed = perf_counter() - started

        if elapsed <= timeout and current == expected:
            return {
                "latency_ms": elapsed * 1000,
                "polls": polls,
                "status": "success",
            }

        if elapsed >= timeout:
            return {
                "latency_ms": None,
                "polls": polls,
                "status": "timeout",
            }

        sleep(interval)

def observe_both(
    conn,
    client,
    collection,
    product_id,
    expected,
    started,
):
    with ThreadPoolExecutor(max_workers=2) as executor:

        pg_future = executor.submit(
            wait_for_state,
            lambda: get_pg_state(conn, product_id),
            expected,
            started,
        )

        qdrant_future = executor.submit(
            wait_for_state,
            lambda: get_qdrant_state(
                client, collection, product_id
            ),
            expected,
            started,
        )

        return {
            "pgvector": pg_future.result(),
            "qdrant": qdrant_future.result(),
        }

def wait_for_sync_complete(conn, product_id, timeout=15):
    started = perf_counter()

    while True:
        row = conn.execute(
            """
            SELECT
                (
                    SELECT COUNT(*)
                    FROM product_changes
                    WHERE product_id = %s
                      AND processed_at IS NULL
                ),
                (
                    SELECT status
                    FROM qdrant_sync_jobs
                    WHERE product_id = %s
                )
            """,
            (product_id, product_id),
        ).fetchone()

        pending_events, job_status = row

        if pending_events == 0 and job_status == "done":
            return

        if perf_counter() - started >= timeout:
            raise TimeoutError(
                f"Sync incomplete: {product_id}, "
                f"events={pending_events}, "
                f"status={job_status}"
            )

        sleep(0.05)


def benchmark_one(conn, client, collection, row):
    product_id = row["product_id"]

    old_state = (
        row["old_price"],
        row["old_stock"],
    )

    new_state = (
        row["new_price"],
        row["new_stock"],
    )

    # 상품 한 개만 변경
    apply_changes([row])

    # 변경 적용 함수 반환 직후 측정 시작
    started = perf_counter()

    try:
        observed = observe_both(
            conn,
            client,
            collection,
            product_id,
            new_state,
            started,
        )

    finally:
        # 변경 전후 값을 뒤집어 기존 값 복구
        reverse = {
            **row,
            "old_price": row["new_price"],
            "new_price": row["old_price"],
            "old_stock": row["new_stock"],
            "new_stock": row["old_stock"],
        }

        apply_changes([reverse])

        restored = observe_both(
            conn,
            client,
            collection,
            product_id,
            old_state,
            perf_counter(),
        )

        if any(
            r["status"] != "success"
            for r in restored.values()
        ):
            raise RuntimeError(
                f"Restore verification failed: {product_id}"
            )
       
        # 추가할 코드
        wait_for_sync_complete(conn, product_id)
        check_initial_state(
            conn, client, collection, [row]
        )


    return {
        "product_id": product_id,
        "scenario": row["scenario"],
        "pgvector": observed["pgvector"],
        "qdrant": observed["qdrant"],
        "restored": True,
    }

# 벤치마크 결과 CSV 저장
def save_results(results, output_path):
    output_path = Path(output_path)

    output_path.parent.mkdir(
        parents=True, exist_ok=True
    )

    fields = [
        "product_id",
        "scenario",
        "pgvector_latency_ms",
        "qdrant_latency_ms",
        "pgvector_polls",
        "qdrant_polls",
        "pgvector_status",
        "qdrant_status",
        "restored",
    ]

    with output_path.open(
        "x", newline="", encoding="utf-8"
    ) as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()

        for r in results:
            writer.writerow({
                "product_id": r["product_id"],
                "scenario": r["scenario"],
                "pgvector_latency_ms": r["pgvector"]["latency_ms"],
                "qdrant_latency_ms": r["qdrant"]["latency_ms"],
                "pgvector_polls": r["pgvector"]["polls"],
                "qdrant_polls": r["qdrant"]["polls"],
                "pgvector_status": r["pgvector"]["status"],
                "qdrant_status": r["qdrant"]["status"],
                "restored": r["restored"],
            })

    print(f"Results saved: {output_path}")

# 벤치마크 결과 통계 계산
def summarize_results(results):
    for engine in ("pgvector", "qdrant"):

        times = [
            r[engine]["latency_ms"]
            for r in results
            if r[engine]["status"] == "success"
        ]

        print(f"\n===== {engine} =====")
        print(f"Total samples: {len(results)}")
        print(f"Success: {len(times)}")
        print(f"Timeouts: {len(results) - len(times)}")

        if times:
            print(f"Min: {min(times):.3f} ms")
            print(f"Max: {max(times):.3f} ms")
            print(f"Mean: {np.mean(times):.3f} ms")
            print(f"p50: {np.percentile(times, 50):.3f} ms")
            print(f"p95: {np.percentile(times, 95):.3f} ms")

    restored_count = sum(
        r["restored"] for r in results
    )

    print(
        f"\nRestored: {restored_count}/{len(results)}"
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument(
    "--output",
    type=Path,
    default=Path("results/sync_latency.csv"),
)

    args = parser.parse_args()
    if args.apply and args.output.exists():
        parser.error("Output file already exists")

    if args.limit <= 0:
        parser.error("--limit must be positive")

    collection = os.environ.get(
        "QDRANT_COLLECTION", "products"
    )

    scenarios = read_scenarios(args.csv)
    selected = scenarios[:args.limit]

    client = get_qdrant_client()

    try:
        with get_pg_connection() as conn:

            check_initial_state(
                conn, client, collection, selected
            )

            if not args.apply:
                print("Dry run: No database changes.")
                return

            results = []

            for row in selected:
                result = benchmark_one(
                    conn, client, collection, row
                )

                results.append(result)

                print(result)

            save_results(results, args.output)
            summarize_results(results)
            print(f"Benchmark completed: {len(results)}")

    finally:
        client.close()


if __name__ == "__main__":
    main()
