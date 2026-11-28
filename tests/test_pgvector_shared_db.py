"""Optional integration of shared loading, A changes and B search."""
from contextlib import redirect_stdout
from io import StringIO
import importlib
import os
from uuid import uuid4
import numpy as np
import pytest
from scripts.search_pgvector import SearchFilters, PgvectorSearch


@pytest.mark.skipif(not os.environ.get("PGVECTOR_TEST_URL"), reason="Set PGVECTOR_TEST_URL for isolated DB test")
def test_shared_loader_changes_and_b_search(monkeypatch, tmp_path):
    import psycopg
    from psycopg import sql
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from alembic import command
    from alembic.config import Config
    from scripts.seed_products import insert_bundle
    from scripts import generate_changes
    from scripts.observe_pgvector_changes import observe_changes

    uri = os.environ["PGVECTOR_TEST_URL"].replace("postgresql+psycopg://", "postgresql://", 1)
    schema = "b_contract_" + uuid4().hex
    engine = create_engine(make_url(uri).set(drivername="postgresql+psycopg"),
                           connect_args={"options": f"-c search_path={schema},public", "connect_timeout": 10})
    with psycopg.connect(uri, autocommit=True, connect_timeout=10) as reader:
        reader.execute("CREATE EXTENSION IF NOT EXISTS vector")
        with reader.transaction():
            reader.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
            reader.execute(sql.SQL("SET LOCAL search_path TO {}, public").format(sql.Identifier(schema)))
            output = StringIO()
            command.upgrade(Config("alembic.ini", output_buffer=output), "head", sql=True)
            reader.execute(output.getvalue().replace("BEGIN;", "").replace("COMMIT;", ""))
        try:
            reader.execute(sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema)))
            vectors = np.eye(3, 384, dtype=np.float32)
            rows = [dict(product_id=pid, parent_asin=f"ASIN{pid}", name="Tent", description="Camping tent",
                         price=price, stock=stock, category="Tents",
                         category_path=["Sports & Outdoors", "Camping & Hiking", "Tents"], embedding=vector)
                    for pid, price, stock, vector in zip([2, 5, 9], [1000, 7000, 2500], [3, 0, 1], vectors)]
            insert_bundle(engine, rows)
            reader.execute("""INSERT INTO products
                (product_id,parent_asin,name,description,price,stock,category,category_path)
                SELECT 99,'NO-VECTOR',name,description,price,stock,category,category_path
                FROM products WHERE product_id=2""")
            client = PgvectorSearch(reader)
            filters = SearchFilters(max_price=5000, in_stock=True)
            assert [r["product_id"] for r in client.search(vectors[0], filters)] == [2, 9]
            assert [r["product_id"] for r in client.search(vectors[0], SearchFilters(5000, True, min_price=2000))] == [9]
            ann = client.search(vectors[0], filters, mode="ann", ef_search=100, iterative_scan="strict_order")
            assert [r["product_id"] for r in ann] == [2, 9]
            assert reader.execute("SHOW hnsw.ef_search").fetchone()[0] == "40"
            assert reader.execute("SHOW hnsw.iterative_scan").fetchone()[0] == "off"

            # Web search uses the SQLAlchemy pool and must restore connection settings.
            from app.search import SearchService
            from app.schemas import VectorSearchRequest
            service = SearchService(engine)
            for mode in ("exact", "ann"):
                result = service.search(VectorSearchRequest(
                    vector=vectors[0].tolist(), engine="pgvector", mode=mode,
                    max_price=5000, in_stock=True,
                ))
                assert [hit.product_id for hit in result.items] == [2, 9]
                assert result.items[0].has_embedding is True
            with engine.connect() as connection:
                assert connection.connection.driver_connection.autocommit is False

            scenarios = generate_changes.generate_scenarios(rows)
            monkeypatch.setattr(generate_changes, "get_engine", lambda: engine)
            monkeypatch.setenv("DATABASE_URL", uri.replace("postgresql://", "postgresql+psycopg://", 1))
            restore = importlib.import_module("scripts.restore_changes")
            monkeypatch.setattr(restore, "engine", engine)
            with monkeypatch.context() as context:
                context.chdir(tmp_path)
                with redirect_stdout(StringIO()):
                    csv_path = generate_changes.save_scenarios(scenarios)
            with redirect_stdout(StringIO()):
                records = observe_changes(reader, scenarios, tmp_path / csv_path,
                                          apply_fn=generate_changes.apply_changes, restore_fn=restore.restore_changes)
            assert len(records) == len(scenarios)
            assert all(row["status"] == "excluded" for row in records)
            assert reader.execute("SELECT price,stock FROM products WHERE product_id=2").fetchone() == (1000, 3)
        finally:
            engine.dispose()
            reader.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

