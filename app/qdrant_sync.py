"""Sequential Qdrant delivery, with durable retries and revision-checked ACKs."""

from contextlib import contextmanager

import numpy as np
from qdrant_client import models
from sqlalchemy import select, text

from app.jobs import JobQueue, WorkError, qdrant_sync_jobs
from app.products import products
from scripts.search_qdrant import DEFAULT_COLLECTION
from scripts.seed_qdrant import PAYLOAD_INDEXES

LOCK_KEY = 485019120


def ensure_collection(client, collection):
    if not client.collection_exists(collection):
        client.create_collection(collection, vectors_config=models.VectorParams(size=384, distance=models.Distance.COSINE))
    info = client.get_collection(collection)
    vector = info.config.params.vectors
    if not isinstance(vector, models.VectorParams) or vector.size != 384 or vector.distance != models.Distance.COSINE:
        raise WorkError("Qdrant requires one 384-dimensional cosine vector")
    for field, schema in PAYLOAD_INDEXES.items():
        existing = info.payload_schema.get(field)
        if existing is not None and existing.data_type != schema:
            raise WorkError(f"Qdrant payload index for {field} is incompatible")
        if existing is None:
            result = client.create_payload_index(collection, field, schema, wait=True)
            if result.status != models.UpdateStatus.COMPLETED:
                raise WorkError(f"Qdrant payload index for {field} did not complete")


class QdrantSyncWorker:
    def __init__(self, engine, client, collection=DEFAULT_COLLECTION, **queue_options):
        self.engine, self.client, self.collection = engine, client, collection
        self.queue = JobQueue(engine, qdrant_sync_jobs, **queue_options)
        self.lock_connection = None
        self.backend_pid = None
        self.collection_ready = False

    @contextmanager
    def locked(self):
        # A dedicated session serializes all remote writes, including lease recovery.
        with self.engine.connect() as connection:
            acquired = connection.execute(text(
                "SELECT pg_try_advisory_lock(:key, hashtext('qdrant_sync_jobs'::regclass::oid::text))"
            ), {"key": LOCK_KEY}).scalar()
            connection.commit()
            if not acquired:
                raise WorkError("Another Qdrant synchronization worker is already running")
            self.lock_connection = connection
            try:
                self.backend_pid = connection.execute(text("SELECT pg_backend_pid()")).scalar()
                connection.commit()
                yield self
            finally:
                self.lock_connection = None
                if not connection.invalidated:
                    connection.execute(text(
                        "SELECT pg_advisory_unlock(:key, hashtext('qdrant_sync_jobs'::regclass::oid::text))"
                    ), {"key": LOCK_KEY})
                    connection.commit()

    def check_lock(self):
        if self.lock_connection is None or self.lock_connection.invalidated:
            raise WorkError("Run synchronization inside its dedicated worker lock")
        pid = self.lock_connection.execute(text("SELECT pg_backend_pid()")).scalar()
        self.lock_connection.commit()
        if pid != self.backend_pid:
            raise WorkError("Synchronization lock session was lost; restart the worker")

    def deliver(self, operation, product_id, product):
        if product is None or product["embedding"] is None:
            result = self.client.delete(self.collection, points_selector=models.PointIdsList(points=[product_id]), wait=True)
            expected = None
        else:
            expected = {field: product[field] for field in PAYLOAD_INDEXES}
            if operation == "upsert":
                result = self.client.upsert(self.collection, points=[models.PointStruct(
                    id=product_id, vector=np.asarray(product["embedding"], dtype=np.float32).tolist(), payload=expected,
                )], wait=True)
            else:
                if not self.client.retrieve(self.collection, ids=[product_id], with_payload=False, with_vectors=False):
                    raise WorkError("Qdrant point is missing; repair or re-seed it before retrying")
                result = self.client.set_payload(self.collection, payload=expected, points=[product_id], wait=True)
        if result.status != models.UpdateStatus.COMPLETED:
            raise WorkError("Qdrant did not confirm completed delivery")
        points = self.client.retrieve(self.collection, ids=[product_id], with_payload=True,
                                      with_vectors=operation == "upsert")
        if expected is None:
            if points:
                raise WorkError("Qdrant point is still visible after deletion")
        elif not points or any(points[0].payload.get(key) != value for key, value in expected.items()):
            raise WorkError("Qdrant payload verification failed")
        elif operation == "upsert" and not np.allclose(points[0].vector, product["embedding"], atol=1e-5):
            raise WorkError("Qdrant vector verification failed")

    def run_once(self):
        self.check_lock()
        job = self.queue.claim()
        if job is None:
            return None
        try:
            if not self.collection_ready:
                ensure_collection(self.client, self.collection)
                self.collection_ready = True
            with self.engine.connect() as connection:
                # One statement snapshots the latest product and the exact event IDs.
                product = connection.execute(select(
                    *products.c,
                    text("ARRAY(SELECT change_id FROM product_changes "
                         "WHERE product_id = products.product_id AND processed_at IS NULL) AS change_ids"),
                ).where(products.c.product_id == job["product_id"])).mappings().one_or_none()
            self.deliver(job["operation"], job["product_id"], product)
            self.check_lock()
            with self.engine.begin() as connection:
                if self.queue.complete(connection, job):
                    if product is not None and product["embedding"] is not None and product["change_ids"]:
                        connection.execute(text("UPDATE product_changes SET processed_at = clock_timestamp() "
                                                "WHERE change_id = ANY(:ids) AND processed_at IS NULL"),
                                           {"ids": product["change_ids"]})
                    status = "done"
                else:
                    status = "superseded"
        except Exception as error:
            # A lost session lock is fatal: never reconnect and continue remote writes.
            if self.lock_connection.invalidated:
                raise
            status = self.queue.fail(job, error)
        return {"product_id": job["product_id"], "status": status}
