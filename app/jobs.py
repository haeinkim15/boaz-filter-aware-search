"""Small durable PostgreSQL queues. Claim briefly; perform work after commit."""

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import BigInteger, Column, DateTime, Integer, MetaData, Table, Text, and_, func, or_, select, update


def job_table(name, *extra):
    return Table(
        name, MetaData(), Column("product_id", Integer, primary_key=True), *extra,
        Column("status", Text), Column("attempts", Integer), Column("run_after", DateTime(timezone=True)),
        Column("locked_until", DateTime(timezone=True)), Column("lock_token", Text),
        Column("last_error", Text), Column("updated_at", DateTime(timezone=True)),
    )


embedding_jobs = job_table("embedding_jobs", Column("model_revision", Text))
qdrant_sync_jobs = job_table("qdrant_sync_jobs", Column("revision", BigInteger), Column("operation", Text))


class JobQueue:
    def __init__(self, engine, table, *, lease_seconds=300, max_attempts=5, retry_seconds=1):
        if lease_seconds <= 0 or max_attempts < 1 or retry_seconds <= 0:
            raise ValueError("Use a positive lease, retry interval and attempt limit")
        self.engine, self.table = engine, table
        self.lease_seconds, self.max_attempts, self.retry_seconds = lease_seconds, max_attempts, retry_seconds

    def claim(self):
        jobs = self.table
        now = func.clock_timestamp()
        with self.engine.begin() as connection:
            # A worker can die on its final attempt. Such leases must not hang forever.
            connection.execute(update(jobs).where(
                jobs.c.status == "running", jobs.c.locked_until <= now, jobs.c.attempts >= self.max_attempts,
            ).values(status="failed", lock_token=None, locked_until=None,
                     last_error="Worker lease expired after the final attempt", updated_at=now))
            due = select(jobs.c.product_id).where(
                jobs.c.attempts < self.max_attempts,
                or_(and_(jobs.c.status == "pending", jobs.c.run_after <= now),
                    and_(jobs.c.status == "running", jobs.c.locked_until <= now)),
            ).order_by(jobs.c.run_after, jobs.c.product_id).limit(1).with_for_update(skip_locked=True)
            pid = connection.execute(due).scalar_one_or_none()
            if pid is None:
                return None
            return dict(connection.execute(update(jobs).where(jobs.c.product_id == pid).values(
                status="running", attempts=jobs.c.attempts + 1, lock_token=uuid4().hex,
                locked_until=now + timedelta(seconds=self.lease_seconds), updated_at=now,
            ).returning(*jobs.c)).mappings().one())

    def owned(self, job):
        jobs = self.table
        conditions = [jobs.c.product_id == job["product_id"], jobs.c.status == "running",
                      jobs.c.lock_token == job["lock_token"], jobs.c.locked_until > func.clock_timestamp()]
        if "revision" in job:
            conditions.append(jobs.c.revision == job["revision"])
        return and_(*conditions)

    def complete(self, connection, job):
        return connection.execute(update(self.table).where(self.owned(job)).values(
            status="done", locked_until=None, lock_token=None, last_error=None, updated_at=func.clock_timestamp(),
        )).rowcount == 1

    def fail(self, job, error):
        terminal = job["attempts"] >= self.max_attempts
        delay = min(60, self.retry_seconds * 2 ** min(job["attempts"] - 1, 10))
        # Do not persist connection strings or backend response bodies in job errors.
        message = str(error) if isinstance(error, WorkError) else type(error).__name__
        with self.engine.begin() as connection:
            changed = connection.execute(update(self.table).where(self.owned(job)).values(
                status="failed" if terminal else "pending", lock_token=None, locked_until=None,
                run_after=func.clock_timestamp() + timedelta(seconds=delay), last_error=message[:1000],
                updated_at=func.clock_timestamp(),
            )).rowcount
        return ("failed" if terminal else "retry") if changed else "superseded"

    def retry_failed(self):
        with self.engine.begin() as connection:
            return connection.execute(update(self.table).where(self.table.c.status == "failed").values(
                status="pending", attempts=0, run_after=func.clock_timestamp(), last_error=None,
                lock_token=None, locked_until=None, updated_at=func.clock_timestamp(),
            )).rowcount


class WorkError(Exception):
    """A safe, actionable worker error which can be persisted for operators."""
