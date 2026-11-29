from time import perf_counter, sleep
from concurrent.futures import ThreadPoolExecutor

from scripts.generate_changes import apply_changes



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

    return {
        "product_id": product_id,
        "scenario": row["scenario"],
        "pgvector": observed["pgvector"],
        "qdrant": observed["qdrant"],
        "restored": True,
    }




def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--limit", type=int, default=1)

    args = parser.parse_args()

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

            print(f"Benchmark completed: {len(results)}")

    finally:
        client.close()


if __name__ == "__main__":
    main()
