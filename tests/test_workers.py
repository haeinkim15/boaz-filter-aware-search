"""Durable pipeline contracts against isolated PostgreSQL and Qdrant stores."""

from contextlib import contextmanager
from io import StringIO
import os
from secrets import token_urlsafe
from unittest.mock import Mock
from uuid import uuid4
import warnings

import numpy as np
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
from qdrant_client import QdrantClient, models
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.engine import make_url

from app.embedding_worker import EmbeddingWorker
from app.jobs import JobQueue, WorkError, embedding_jobs, qdrant_sync_jobs
from app.main import app, get_repository, get_search_service
from app.products import ProductConflict, ProductRepository, products
from app.qdrant_sync import QdrantSyncWorker
from app.schemas import ProductCreate
from app.search import SearchService

VECTOR = np.eye(1, 384, dtype=np.float32)[0]


@pytest.fixture
def engine():
    uri = os.environ.get("PGVECTOR_TEST_URL")
    if not uri:
        pytest.skip("Set PGVECTOR_TEST_URL for isolated worker integration tests")
    uri = uri.replace("postgresql+psycopg://", "postgresql://", 1)
    schema = "workers_test_" + uuid4().hex
    engine = create_engine(make_url(uri).set(drivername="postgresql+psycopg"),
                           connect_args={"options": f"-c search_path={schema},public", "connect_timeout": 5})
    with psycopg.connect(uri, autocommit=True, connect_timeout=5) as admin:
        admin.execute("CREATE EXTENSION IF NOT EXISTS vector")
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            with engine.begin() as connection:
                ddl = StringIO()
                command.upgrade(Config("alembic.ini", output_buffer=ddl), "head", sql=True)
                connection.exec_driver_sql(ddl.getvalue().replace("BEGIN;", "").replace("COMMIT;", ""))
            yield engine
        finally:
            engine.dispose()
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def remote():
    url = os.environ.get("QDRANT_TEST_URL")
    client = QdrantClient(url=url, timeout=10) if url else QdrantClient(":memory:")
    collection = "workers_test_" + uuid4().hex
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Payload indexes.*", category=UserWarning)
        try:
            yield client, collection
        finally:
            if client.collection_exists(collection):
                client.delete_collection(collection)
            client.close()


def add(engine, pid=7, vector=None):
    return ProductRepository(engine).create(ProductCreate(
        product_id=pid, parent_asin=f"WORKER-{pid}", name="Camping tent", description="Lightweight two person tent",
        price=4999, stock=3, category_path=["Sports & Outdoors", "Camping & Hiking", "Tents"],
        embedding=vector.tolist() if vector is not None else None,
    ))


def job(engine, table, pid=7):
    with engine.connect() as connection:
        row = connection.execute(select(table).where(table.c.product_id == pid)).mappings().one_or_none()
        return dict(row) if row else None


def due(engine, table, pid=7, *, expire=False):
    values = {"run_after": text("clock_timestamp() - interval '1 second'")}
    if expire:
        values["locked_until"] = text("clock_timestamp() - interval '1 second'")
    with engine.begin() as connection:
        connection.execute(update(table).where(table.c.product_id == pid).values(**values))


def embed(engine, **options):
    encoder = Mock()
    encoder.encode.return_value = VECTOR
    worker = EmbeddingWorker(engine, encoder_factory=lambda: encoder, **options)
    return worker, encoder


@contextmanager
def synchronizer(engine, remote, **options):
    client, collection = remote
    worker = QdrantSyncWorker(engine, client, collection, **options)
    with worker.locked():
        yield worker


def test_registration_embedding_search_and_qdrant_delivery(engine, remote, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    token = token_urlsafe(32)
    monkeypatch.setenv("BOAZ_WRITE_TOKEN", token)
    repo = ProductRepository(engine)
    service = SearchService(engine)
    service._qdrant, service.collection = remote
    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_search_service] = lambda: service
    try:
        with TestClient(app) as api:
            response = api.post("/api/products", headers={"Authorization": f"Bearer {token}"}, json={
                "product_id": 7, "parent_asin": "API-WORKER", "name": "Camping tent",
                "description": "Lightweight two person tent", "price": 4999, "stock": 3,
                "category_path": ["Sports & Outdoors", "Camping & Hiking", "Tents"],
            })
            assert response.status_code == 201
            assert response.json()["embedding_status"] == "pending"
            assert job(engine, embedding_jobs)["status"] == "pending"
            assert job(engine, qdrant_sync_jobs) is None
            worker, encoder = embed(engine)
            assert worker.run_once()["status"] == "done"
            encoder.encode.assert_called_once_with("Camping tent\nLightweight two person tent")
            state = api.get("/api/products/7").json()
            assert (state["embedding_status"], state["qdrant_status"]) == ("ready", "pending")
            request = {"vector": VECTOR.tolist(), "max_price": 5000, "in_stock": True}
            assert api.post("/api/search", json={**request, "engine": "pgvector"}).json()["items"][0]["product_id"] == 7
            with synchronizer(engine, remote) as sync:
                assert sync.run_once()["status"] == "done"
            assert api.get("/api/products/7").json()["qdrant_status"] == "ready"
            result = api.post("/api/search", json={**request, "engine": "qdrant"})
            assert result.status_code == 200
            assert result.json()["items"][0]["score"] == pytest.approx(1)
            assert worker.run_once() is None
    finally:
        app.dependency_overrides.clear()


def test_transactional_enqueue_and_supplied_embedding(engine):
    with pytest.raises(RuntimeError):
        with engine.begin() as connection:
            connection.execute(text("""INSERT INTO products
                (product_id,parent_asin,name,description,price,stock,category,category_path)
                VALUES (7,'ROLLBACK','Tent','Demo',1000,1,'Tents',ARRAY['Tents'])"""))
            raise RuntimeError("rollback")
    assert job(engine, embedding_jobs) is None
    add(engine, vector=VECTOR)
    assert job(engine, embedding_jobs) is None
    assert job(engine, qdrant_sync_jobs)["operation"] == "upsert"


def test_model_is_reused_and_failed_work_is_retried_without_losing_product(engine):
    add(engine)
    add(engine, pid=8)
    worker, encoder = embed(engine)
    encoder.encode.side_effect = [RuntimeError("model unavailable"), VECTOR, VECTOR]
    assert worker.run_once()["status"] == "retry"
    assert ProductRepository(engine).get(7).has_embedding is False
    assert job(engine, embedding_jobs)["last_error"] == "RuntimeError"
    assert worker.run_once()["status"] == "done"
    due(engine, embedding_jobs)
    assert worker.run_once()["status"] == "done"
    assert worker.encoder is encoder
    assert job(engine, embedding_jobs)["attempts"] == 2


def test_exhausted_jobs_can_be_reset_and_a_final_crashed_lease_is_failed(engine):
    add(engine)
    worker, encoder = embed(engine, max_attempts=1)
    encoder.encode.side_effect = RuntimeError("offline")
    assert worker.run_once()["status"] == "failed"
    assert ProductRepository(engine).get(7).embedding_status == "failed"
    assert worker.queue.retry_failed() == 1
    claimed = worker.queue.claim()
    assert claimed["attempts"] == 1
    due(engine, embedding_jobs, expire=True)
    assert worker.queue.claim() is None
    assert job(engine, embedding_jobs)["status"] == "failed"


def test_expired_owner_cannot_write_an_embedding_after_another_claim(engine):
    add(engine)
    first, encoder = embed(engine)
    other = JobQueue(engine, embedding_jobs)

    def slow_inference(_text):
        due(engine, embedding_jobs, expire=True)
        assert other.claim()["attempts"] == 2
        return VECTOR

    encoder.encode.side_effect = slow_inference
    assert first.run_once()["status"] == "superseded"
    assert ProductRepository(engine).get(7).has_embedding is False
    due(engine, embedding_jobs, expire=True)
    replacement, _ = embed(engine)
    assert replacement.run_once()["status"] == "done"


def test_two_embedding_consumers_skip_a_locked_job(engine):
    add(engine)
    add(engine, pid=8)
    queue = JobQueue(engine, embedding_jobs)
    with engine.begin() as first:
        first.execute(select(embedding_jobs).where(embedding_jobs.c.product_id == 7).with_for_update())
        assert queue.claim()["product_id"] == 8
        assert queue.claim() is None
    assert queue.claim()["product_id"] == 7


def test_price_changes_keep_an_unfinished_initial_upsert_and_use_latest_payload(engine, remote):
    add(engine, vector=VECTOR)
    repo = ProductRepository(engine)
    repo.update(7, {"price": 4000})
    assert job(engine, qdrant_sync_jobs)["operation"] == "upsert"
    with synchronizer(engine, remote) as sync:
        assert sync.run_once()["status"] == "done"
        previous_revision = job(engine, qdrant_sync_jobs)["revision"]
        repo.update(7, {"price": 4000})
        assert job(engine, qdrant_sync_jobs)["revision"] == previous_revision
        with pytest.raises(ProductConflict):
            repo.delete(7)
        repo.update(7, {"stock": 0})
        assert job(engine, qdrant_sync_jobs)["operation"] == "payload"
        assert sync.run_once()["status"] == "done"
    client, collection = remote
    point = client.retrieve(collection, ids=[7], with_vectors=True)[0]
    assert point.payload == {"price": 4000, "stock": 0, "category": "Tents"}
    np.testing.assert_allclose(point.vector, VECTOR)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM product_changes WHERE processed_at IS NULL")).scalar() == 0


def test_new_event_during_remote_delivery_is_not_acknowledged(engine, remote, monkeypatch):
    add(engine, vector=VECTOR)
    repo = ProductRepository(engine)
    client, _ = remote
    with synchronizer(engine, remote) as sync:
        assert sync.run_once()["status"] == "done"
        repo.update(7, {"price": 4000})
        original = client.set_payload

        def concurrent_change(*args, **kwargs):
            result = original(*args, **kwargs)
            repo.update(7, {"stock": 0})
            return result

        with monkeypatch.context() as context:
            context.setattr(client, "set_payload", concurrent_change)
            assert sync.run_once()["status"] == "superseded"
        with engine.connect() as connection:
            assert connection.execute(text("SELECT count(*) FROM product_changes WHERE processed_at IS NULL")).scalar() == 2
        assert sync.run_once()["status"] == "done"
    assert client.retrieve(remote[1], ids=[7])[0].payload["stock"] == 0


def test_missing_point_or_unconfirmed_write_remains_retryable(engine, remote, monkeypatch):
    add(engine, vector=VECTOR)
    client, collection = remote
    with synchronizer(engine, remote) as sync:
        original = client.upsert
        with monkeypatch.context() as context:
            context.setattr(client, "upsert", lambda *a, **k: models.UpdateResult(
                operation_id=1, status=models.UpdateStatus.ACKNOWLEDGED,
            ))
            assert sync.run_once()["status"] == "retry"
        assert job(engine, qdrant_sync_jobs)["status"] == "pending"
        due(engine, qdrant_sync_jobs)
        assert sync.run_once()["status"] == "done"
        client.delete(collection, points_selector=models.PointIdsList(points=[7]), wait=True)
        ProductRepository(engine).update(7, {"price": 4000})
        assert sync.run_once()["status"] == "retry"
        assert "missing" in job(engine, qdrant_sync_jobs)["last_error"]
        with engine.connect() as connection:
            assert connection.execute(text("SELECT processed_at FROM product_changes")).scalar() is None
        original(collection, points=[models.PointStruct(
            id=7, vector=VECTOR.tolist(), payload={"price": 4999, "stock": 3, "category": "Tents"},
        )], wait=True)
        due(engine, qdrant_sync_jobs)
        assert sync.run_once()["status"] == "done"


def test_crash_after_remote_success_is_replayed_without_reencoding(engine, remote):
    add(engine)
    worker, encoder = embed(engine)
    assert worker.run_once()["status"] == "done"
    with synchronizer(engine, remote) as sync:
        claimed = sync.queue.claim()
        from app.qdrant_sync import ensure_collection
        ensure_collection(remote[0], remote[1])
        with engine.connect() as connection:
            product = connection.execute(select(products).where(products.c.product_id == 7)).mappings().one()
        sync.deliver(claimed["operation"], 7, product)
        # Simulate process loss before the completion transaction.
        due(engine, qdrant_sync_jobs, expire=True)
    with synchronizer(engine, remote) as restarted:
        assert restarted.run_once()["status"] == "done"
    encoder.encode.assert_called_once()
    assert worker.run_once() is None


def test_deletion_cancels_embedding_and_removes_qdrant_point(engine, remote):
    add(engine)
    repo = ProductRepository(engine)
    assert repo.delete(7)
    assert job(engine, embedding_jobs) is None
    worker, encoder = embed(engine)
    assert worker.run_once() is None
    encoder.encode.assert_not_called()
    with synchronizer(engine, remote) as sync:
        assert sync.run_once()["status"] == "done"
        add(engine, vector=VECTOR)
        assert sync.run_once()["status"] == "done"
        assert repo.delete(7)
        assert sync.run_once()["status"] == "done"
    assert remote[0].retrieve(remote[1], ids=[7]) == []


def test_only_one_qdrant_writer_can_hold_the_session_lock(engine, remote):
    with synchronizer(engine, remote):
        with pytest.raises(WorkError, match="already running"):
            with synchronizer(engine, remote):
                pass


def test_completed_remote_write_with_wrong_payload_is_not_acknowledged(engine, remote, monkeypatch):
    add(engine, vector=VECTOR)
    client, collection = remote
    original = client.upsert

    def corrupt_payload(*args, **kwargs):
        result = original(*args, **kwargs)
        client.set_payload(collection, payload={"price": 1}, points=[7], wait=True)
        return result

    with synchronizer(engine, remote) as sync:
        with monkeypatch.context() as context:
            context.setattr(client, "upsert", corrupt_payload)
            assert sync.run_once()["status"] == "retry"
        assert "verification failed" in job(engine, qdrant_sync_jobs)["last_error"]
        due(engine, qdrant_sync_jobs)
        assert sync.run_once()["status"] == "done"


def test_invalid_model_revision_does_not_load_the_encoder(engine):
    add(engine)
    with engine.begin() as connection:
        connection.execute(update(embedding_jobs).values(model_revision="other-model"))
    worker, encoder = embed(engine, max_attempts=1)
    assert worker.run_once()["status"] == "failed"
    encoder.encode.assert_not_called()


def test_delayed_commit_with_a_lower_event_id_is_not_skipped(engine, remote):
    add(engine, vector=VECTOR)
    add(engine, pid=8, vector=VECTOR)
    with synchronizer(engine, remote) as sync:
        assert sync.run_once()["status"] == "done"
        assert sync.run_once()["status"] == "done"
        with engine.begin() as delayed:
            delayed.execute(update(products).where(products.c.product_id == 7).values(price=4000))
            ProductRepository(engine).update(8, {"stock": 0})
            assert sync.run_once()["product_id"] == 8
        assert sync.run_once()["product_id"] == 7
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM product_changes WHERE processed_at IS NULL")).scalar() == 0
