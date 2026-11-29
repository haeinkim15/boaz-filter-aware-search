"""Read-only verification of A's bundle against both live stores, outside timing."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np
import psycopg

from scripts.benchmark_data import BenchmarkData, require, write_json


def postgres_dsn(value):
    if value.startswith("postgresql+psycopg://"):
        return "postgresql://" + value[len("postgresql+psycopg://"):]
    require(value.startswith("postgresql://"), "Set DATABASE_URL to a PostgreSQL URL")
    return value


def public_url(value):
    parts=urlsplit(value)
    require(parts.scheme in ("http","https") and parts.hostname is not None,"Invalid service URL")
    host=parts.hostname
    if ":" in host:
        host=f"[{host}]"
    return f"{parts.scheme}://{host}"+(f":{parts.port}" if parts.port else "")+parts.path


def check_product(data, pid, price, stock, category, vector):
    require(type(pid) is int and pid in data.index, "Unknown or invalid product ID")
    i = data.index[pid]
    require((price,stock,category) == (int(data.price[i]),int(data.stock[i]),str(data.category[i])), f"Metadata mismatch for product {pid}")
    v = np.asarray(vector, dtype=np.float32)
    require(v.shape == (384,) and np.isfinite(v).all(), f"Invalid vector for product {pid}")
    require(np.allclose(v,data.vectors[i],atol=1e-5,rtol=1e-5), f"Vector mismatch for product {pid}")


def verify(data, output, api_url):
    from scripts.search_qdrant import open_qdrant, DEFAULT_COLLECTION
    output = Path(output)
    require(not output.exists(), "Use a new snapshot output file")
    checked_at = datetime.now(timezone.utc).isoformat()
    pg_ids = set()
    with psycopg.connect(postgres_dsn(os.environ.get("DATABASE_URL","")), autocommit=True, connect_timeout=10) as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            pg_version = conn.execute("SELECT version()").fetchone()[0]
            vector_version = conn.execute("SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()[0]
            with conn.cursor(name="d_snapshot") as cur:
                cur.execute("SELECT product_id,price,stock,category,embedding::text FROM products WHERE embedding IS NOT NULL")
                for pid,price,stock,category,embedding in cur:
                    check_product(data,pid,price,stock,category,json.loads(embedding))
                    require(pid not in pg_ids,"Duplicate PostgreSQL ID")
                    pg_ids.add(pid)
    require(pg_ids == set(data.index), "PostgreSQL searchable ID set differs from the bundle")
    collection = os.environ.get("QDRANT_COLLECTION") or DEFAULT_COLLECTION
    qids = set()
    client = open_qdrant()
    try:
        info = client.get_collection(collection)
        require(str(info.status).lower().split(".")[-1] == "green", "Qdrant collection is not green")
        offset = None
        while True:
            points, offset = client.scroll(collection, limit=256, offset=offset, with_payload=True, with_vectors=True)
            for point in points:
                payload = point.payload or {}
                check_product(data,point.id,payload.get("price"),payload.get("stock"),payload.get("category"),point.vector)
                require(point.id not in qids,"Duplicate Qdrant ID")
                qids.add(point.id)
            if offset is None:
                break
        require(qids == pg_ids,"Qdrant searchable ID set differs from PostgreSQL")
        details = info.model_dump(mode="json")
    finally:
        client.close()
    output.parent.mkdir(parents=True,exist_ok=True)
    write_json(output,{"verified":True,"checked_at_utc":checked_at,"finished_at_utc":datetime.now(timezone.utc).isoformat(),
        "product_hashes":data.hashes,"postgres_count":len(pg_ids),"qdrant_count":len(qids),
        "postgres_version":pg_version,"pgvector_version":vector_version,"qdrant_collection":collection,
        "qdrant_url":public_url(os.environ.get("QDRANT_URL") or "http://127.0.0.1:"+os.environ.get("QDRANT_PORT","6333")),
        "qdrant_config":details,"expected_api_url":public_url(api_url).rstrip("/"),
        "limitations":"Verification is outside timing and is not an atomic cross-database snapshot. Stop writes until benchmark completion. Empty embedding products are excluded from the PostgreSQL searchable universe."})
    print(f"Verified {len(pg_ids)} IDs, metadata and vectors in both stores")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data",default="data/processed/products_30000.parquet")
    p.add_argument("--output",default="data/benchmarks/snapshot.json")
    p.add_argument("--api-url",default="http://127.0.0.1:8000")
    args=p.parse_args()
    verify(BenchmarkData(args.data),args.output,args.api_url)


if __name__=="__main__":
    try:
        main()
    except Exception as error:
        # Connection URLs and backend bodies must not enter shared result artifacts.
        raise SystemExit(f"Snapshot verification failed ({type(error).__name__}); check local configuration and bundle alignment") from None
