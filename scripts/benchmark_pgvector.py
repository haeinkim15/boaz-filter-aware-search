"""Measure exact and ANN search on a fixed bundle, filters and shared query vectors."""
import argparse
import csv
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import os
import platform
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

import numpy as np
import psycopg
if __package__:
    from .search_pgvector import PgvectorSearch, SearchFilters
    from .generate_embeddings import MODEL_NAME, MODEL_REVISION
else:
    from search_pgvector import PgvectorSearch, SearchFilters
    from generate_embeddings import MODEL_NAME, MODEL_REVISION


def select_filters(conn, targets=(0.5, 0.1, 0.01, 0.001)):
    total = conn.execute("SELECT count(*) FROM products WHERE embedding IS NOT NULL").fetchone()[0]
    if not total:
        raise ValueError("No loaded products")
    # Prices may be tied, so report achieved selectivity instead of claiming an exact target.
    prices = [row[0] for row in conn.execute(
        "SELECT price FROM products WHERE embedding IS NOT NULL AND stock > 0 ORDER BY price"
    )]
    if not prices:
        raise ValueError("No in-stock products")
    cases = []
    for target in targets:
        wanted = max(1, round(total * target))
        threshold = prices[min(wanted - 1, len(prices) - 1)]
        filters = SearchFilters(max_price=threshold, in_stock=True)
        where, params = filters.sql()
        actual = conn.execute("SELECT count(*) FROM products WHERE embedding IS NOT NULL AND (" + where + ")", params).fetchone()[0]
        cases.append({"name": f"target_{target:g}", "target": target, "count": actual,
                      "actual": actual / total, "filters": filters})
    # Include a category + price + stock case independently of the target groups.
    category = conn.execute(
        "SELECT category FROM products WHERE embedding IS NOT NULL AND stock>0 GROUP BY category "
        "ORDER BY count(*) DESC, category LIMIT 1"
    ).fetchone()[0]
    filters = SearchFilters(max_price=prices[len(prices) // 2], in_stock=True, category=category)
    where, params = filters.sql()
    actual = conn.execute("SELECT count(*) FROM products WHERE embedding IS NOT NULL AND (" + where + ")", params).fetchone()[0]
    cases.append({"name": "category_price_stock", "target": None, "count": actual,
                  "actual": actual / total, "filters": filters})
    return total, cases


def plan_indexes(node):
    result = []
    if "Index Name" in node:
        result.append(node["Index Name"])
    for child in node.get("Plans", []):
        result.extend(plan_indexes(child))
    return result


def recall_at_k(actual, expected):
    if not expected:
        return None
    return len({r["product_id"] for r in actual} & {r["product_id"] for r in expected}) / len(expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queries", type=Path, default=Path("data/queries"))
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--m", type=int, choices=range(2, 101), help="Rebuild HNSW for a controlled index experiment")
    parser.add_argument("--ef-construction", type=int, default=64)
    parser.add_argument("--bundle", type=Path, help="Record the validated input bundle in benchmark metadata")
    args = parser.parse_args()
    if args.repeats < 1 or (args.output_dir.exists() and
                          (not args.output_dir.is_dir() or any(args.output_dir.iterdir()))):
        parser.error("Use positive repeats and a new or empty output directory")
    manifest = json.loads((args.queries / "queries.json").read_text(encoding="utf-8"))
    vector_path = args.queries / "query_vectors.npy"
    if hashlib.sha256(vector_path.read_bytes()).hexdigest() != manifest["sha256"]:
        raise ValueError("Query vector checksum mismatch")
    if (manifest["model_name"], manifest["model_revision"]) != (MODEL_NAME, MODEL_REVISION):
        raise ValueError("Query model mismatch")
    vectors = np.load(vector_path, allow_pickle=False)
    if vectors.dtype != np.float32 or vectors.shape != (len(manifest["queries"]), 384):
        raise ValueError("Query shape or dtype mismatch")
    if not np.isfinite(vectors).all() or not np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-5):
        raise ValueError("Query vectors must be finite and normalized")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=10, prepare_threshold=None) as conn:
        client = PgvectorSearch(conn)
        build_ms = None
        if args.m is not None:
            if not 2 * args.m <= args.ef_construction <= 1000:
                raise ValueError("ef_construction must be between 2*m and 1000")
            start = perf_counter()
            with conn.transaction():
                conn.execute("SET LOCAL maintenance_work_mem = '256MB'")
                conn.execute("DROP INDEX products_embedding_idx")
                conn.execute(f"CREATE INDEX products_embedding_idx ON products USING hnsw "
                             f"(embedding vector_cosine_ops) WITH (m={args.m}, ef_construction={args.ef_construction})")
                conn.execute("ANALYZE products")
            build_ms = (perf_counter() - start) * 1000
        total, cases = select_filters(conn)
        index_defs = conn.execute(
            "SELECT indexname,indexdef FROM pg_indexes WHERE schemaname=current_schema() AND tablename='products'"
        ).fetchall()
        meta = {"created_at": datetime.now(timezone.utc).isoformat(), "rows": total,
                "repeats": args.repeats, "seed": args.seed, "queries": manifest,
                "postgres": conn.execute("SELECT version()").fetchone()[0],
                "pgvector": conn.execute("SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()[0],
                "indexes": index_defs, "cases": [{**{k: v for k, v in c.items() if k != "filters"},
                                                "filters": asdict(c["filters"])} for c in cases],
                "latency_scope": "client search call: transaction, local settings, SQL, fetch and sorting; excludes model encoding, connection and adapter initialization",
                "method": "serial warm-cache exploratory benchmark; randomized case/config/query order per repeat",
                "ann_note": "planner mode is unmodified; hnsw mode discourages seqscan/bitmap/sort and checks EXPLAIN",
                "recall_denominator": "min(10, eligible count), verified against exact result length",
                "index_build_is_outside_timed_scope": True}
        meta["prepare_threshold"] = None
        meta["client_runtime"] = {"python": platform.python_version(), "platform": platform.platform(),
                                  "logical_cpus": os.cpu_count(),
                                  "packages": {name: version(name) for name in ("numpy", "psycopg", "pgvector", "pyarrow")}}
        meta["server_settings"] = {name: conn.execute("SELECT current_setting(%s)", (name,)).fetchone()[0]
                                   for name in ("shared_buffers", "work_mem", "maintenance_work_mem", "jit", "max_parallel_workers_per_gather")}
        meta["database"] = conn.execute("SELECT current_database()").fetchone()[0]
        meta["index_build_ms"] = build_ms
        meta["index_build_maintenance_work_mem"] = "256MB" if args.m is not None else None
        if args.bundle:
            meta["product_bundle"] = json.loads((args.bundle / "embedding_metadata.json").read_text(encoding="utf-8"))
            expected_ids = np.load(args.bundle / "product_ids.npy", allow_pickle=False)
            actual_ids = np.array([r[0] for r in conn.execute("SELECT product_id FROM products WHERE embedding IS NOT NULL ORDER BY product_id")], dtype=np.int64)
            if meta["product_bundle"]["row_count"] != total or not np.array_equal(np.sort(expected_ids), actual_ids):
                raise ValueError("Database rows/IDs do not match benchmark bundle")
            with (args.bundle / "embeddings.npy").open("rb") as stream:
                meta["embeddings_sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        configs = [{"name": "exact", "mode": "exact"}]
        for strategy in ("planner", "hnsw"):
            for ef in (40, 100, 200):
                for scan in ("off", "strict_order", "relaxed_order"):
                    configs.append({"name": f"{strategy}_ef{ef}_{scan}", "mode": "ann",
                                    "ef_search": ef, "iterative_scan": scan, "hnsw_only": strategy == "hnsw"})
        truth, plans = {}, {}
        for ci, case in enumerate(cases):
            for qi, vector in enumerate(vectors):
                truth[ci, qi] = client.search(vector, case["filters"], mode="exact")
                if len(truth[ci, qi]) != min(10, case["count"]):
                    raise ValueError("Incomplete exact ground truth")
                for config in configs:
                    options = {k: v for k, v in config.items() if k != "name"}
                    plan = client.explain(vector, case["filters"], **options)
                    plans[f"{ci}:{qi}:{config['name']}"] = plan
                    if config["mode"] == "exact" and "products_embedding_idx" in plan_indexes(plan[0]["Plan"]):
                        raise ValueError("HNSW appeared in exact ground truth")
                    client.search(vector, case["filters"], **options)
        rows = []
        rng = np.random.default_rng(args.seed)
        jobs = [(ci, qi, config) for ci in range(len(cases))
                for qi in range(len(vectors)) for config in configs]
        for repeat in range(args.repeats):
            for index in rng.permutation(len(jobs)):
                ci, qi, config = jobs[index]
                case = cases[ci]
                options = {k: v for k, v in config.items() if k != "name"}
                start = perf_counter()
                result = client.search(vectors[qi], case["filters"], **options)
                elapsed = (perf_counter() - start) * 1000
                plan = plans[f"{ci}:{qi}:{config['name']}"][0]["Plan"]
                rows.append({"case": case["name"], "actual_selectivity": case["actual"],
                             "eligible": case["count"], "query_id": qi, "repeat": repeat,
                             "config": config["name"], "latency_ms": elapsed,
                             "recall_at_10": recall_at_k(result, truth[ci, qi]),
                             "returned": len(result), "expected": len(truth[ci, qi]),
                             "hnsw_used": "products_embedding_idx" in plan_indexes(plan)})
            print(f"Repeat {repeat + 1}/{args.repeats} complete", flush=True)
        with (args.output_dir / "measurements.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        summaries = []
        for case in cases:
            for config in configs:
                selected = [r for r in rows if r["case"] == case["name"] and r["config"] == config["name"]]
                latencies = [r["latency_ms"] for r in selected]
                recalls = [r["recall_at_10"] for r in selected if r["recall_at_10"] is not None]
                summaries.append({"case": case["name"], "config": config["name"],
                                  "eligible": case["count"], "actual_selectivity": case["actual"],
                                  "samples": len(selected), "recall_at_10": float(np.mean(recalls)) if recalls else None,
                                  "p50_ms": float(np.percentile(latencies, 50)),
                                  "p95_ms": float(np.percentile(latencies, 95)),
                                  "short_results": sum(r["returned"] < r["expected"] for r in selected),
                                  "hnsw_used_fraction": float(np.mean([r["hnsw_used"] for r in selected]))})
        (args.output_dir / "metadata.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (args.output_dir / "plans.json").write_text(json.dumps(plans, indent=2) + "\n", encoding="utf-8")
        (args.output_dir / "summary.json").write_text(json.dumps(summaries, indent=2) + "\n", encoding="utf-8")
        print(f"Saved {len(rows)} observations to {args.output_dir}", flush=True)


if __name__ == "__main__":
    main()

