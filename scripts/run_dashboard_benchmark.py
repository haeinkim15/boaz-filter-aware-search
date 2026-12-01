"""Prepare an isolated local sample benchmark using the existing team tools."""
import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen

from alembic import command
from alembic.config import Config
import psycopg
from psycopg import sql
from sqlalchemy import text

from app.db import database_url, open_engine
from scripts.benchmark_data import BenchmarkData
from scripts.benchmark_search import run
from scripts.prepare_benchmark import prepare
from scripts.search_qdrant import open_qdrant
from scripts.seed_products import insert_bundle, load_bundle
from scripts.seed_qdrant import seed_collection
from scripts.verify_benchmark_snapshot import verify


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data/sample/products_1000.parquet"))
    parser.add_argument("--queries", type=Path, default=Path("data/queries"))
    parser.add_argument("--database", default="boaz_dashboard_benchmark")
    parser.add_argument("--collection", default="dashboard_benchmark_1000")
    parser.add_argument("--port", type=int, default=8013)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--source-revision", required=True)
    args = parser.parse_args()
    original = database_url()
    if original is None or args.repeats < 1 or not 1024 <= args.port <= 65535:
        parser.error("Set DATABASE_URL, positive repeats and an unprivileged local port")
    if args.database == original.database or not args.database.startswith("boaz_dashboard_benchmark"):
        parser.error("Use a separate boaz_dashboard_benchmark database")
    if args.collection == os.environ.get("QDRANT_COLLECTION", "products") or not args.collection.startswith("dashboard_benchmark"):
        parser.error("Use a separate dashboard_benchmark collection")
    bundle = args.data.with_name(args.data.stem + "_embeddings")
    rows = load_bundle(args.data, bundle)
    data = BenchmarkData(args.data)
    url = original.set(database=args.database)
    # Only create a dedicated database. Existing databases are never dropped,
    # truncated, overwritten or seeded if nonempty; snapshot validation gates use.
    with psycopg.connect(original.set(drivername="postgresql").render_as_string(hide_password=False), autocommit=True, connect_timeout=5) as admin:
        if not admin.execute("SELECT 1 FROM pg_database WHERE datname=%s", (args.database,)).fetchone():
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(args.database)))
    os.environ["DATABASE_URL"] = url.render_as_string(hide_password=False)
    os.environ["QDRANT_COLLECTION"] = args.collection
    command.upgrade(Config("alembic.ini"), "head")
    engine = open_engine(url)
    try:
        with engine.connect() as conn:
            count = conn.execute(text("SELECT count(*) FROM products")).scalar_one()
        if not count:
            insert_bundle(engine, rows)
    finally:
        engine.dispose()
    client = open_qdrant()
    try:
        seed_collection(client, args.collection, rows)
    finally:
        client.close()
    run_id = datetime.now(timezone.utc).strftime("sample1000_%Y%m%d_%H%M%S")
    root = Path("data/dashboard-benchmarks")
    work = root / "work" / run_id
    work.mkdir(parents=True)
    prepare(data, args.queries, work / "workload")
    api_url = f"http://127.0.0.1:{args.port}"
    process = None
    # Child inherits only this process's dedicated database/collection settings.
    # The catalog and dashboard server configurations are unaffected.
    with (work / "api.log").open("w", encoding="utf-8") as log:
        try:
            process = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(args.port)],
                                       stdout=log, stderr=subprocess.STDOUT,
                                       creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            deadline = time.monotonic() + 45
            while True:
                if process.poll() is not None:
                    raise RuntimeError("Isolated API failed to start; inspect api.log")
                try:
                    with urlopen(api_url + "/openapi.json", timeout=1) as response:
                        if response.status == 200:
                            break
                except (URLError, OSError, TimeoutError):
                    if time.monotonic() >= deadline:
                        raise TimeoutError("Isolated benchmark API startup timed out")
                    time.sleep(.2)
            verify(data, work / "snapshot.json", api_url)
            result = run(data, work / "workload", work / "snapshot.json", root / "runs" / run_id,
                         api_url, repeats=args.repeats, warmup=1, source_revision=args.source_revision)
            if result["status"] != "completed":
                raise RuntimeError("Benchmark has failures; it will not be exposed in the dashboard")
            # Detect drift during the run too. Failed postchecks invalidate the
            # run rather than publishing potentially inconsistent measurements.
            try:
                verify(data, work / "snapshot_after.json", api_url)
            except Exception:
                import json
                info = root / "runs" / run_id / "run.json"
                payload = json.loads(info.read_text(encoding="utf-8"))
                payload["status"] = "invalid_snapshot"
                info.write_text(json.dumps(payload, indent=2), encoding="utf-8")
                raise
            print(f"Dashboard result: {root / 'runs' / run_id}", flush=True)
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


if __name__ == "__main__":
    main()
