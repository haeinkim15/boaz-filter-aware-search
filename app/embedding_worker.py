"""Generate product embeddings once and commit them with the sync outbox."""

from sqlalchemy import select, update

from app.jobs import JobQueue, WorkError, embedding_jobs
from app.products import products
from scripts.generate_embeddings import MODEL_REVISION, TEXT_TEMPLATE
from scripts.query_encoder import TextEncoder
from scripts.search_pgvector import validate_search


class EmbeddingWorker:
    def __init__(self, engine, *, encoder_factory=TextEncoder, **queue_options):
        self.engine = engine
        self.queue = JobQueue(engine, embedding_jobs, **queue_options)
        self.encoder_factory = encoder_factory
        self.encoder = None

    def run_once(self):
        job = self.queue.claim()
        if job is None:
            return None
        try:
            if job["model_revision"] != MODEL_REVISION:
                raise WorkError("Embedding job uses a different model revision")
            with self.engine.connect() as connection:
                product = connection.execute(select(products).where(
                    products.c.product_id == job["product_id"],
                )).mappings().one_or_none()
            if product is None:
                return {"product_id": job["product_id"], "status": "superseded"}
            if self.encoder is None:
                self.encoder = self.encoder_factory()
            vector = validate_search(self.encoder.encode(TEXT_TEMPLATE.format(**product)), 10, "exact")
            with self.engine.begin() as connection:
                # Match product -> job lock order used by DELETE / the enqueue trigger.
                current = connection.execute(select(products.c.product_id).where(
                    products.c.product_id == job["product_id"],
                ).with_for_update()).scalar_one_or_none()
                if current is None or not self.queue.complete(connection, job):
                    status = "superseded"
                else:
                    # The AFTER trigger queues the Qdrant upsert in this same transaction.
                    connection.execute(update(products).where(products.c.product_id == current).values(embedding=vector))
                    status = "done"
        except Exception as error:
            status = self.queue.fail(job, error)
        return {"product_id": job["product_id"], "status": status}
