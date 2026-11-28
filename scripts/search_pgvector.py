"""Synchronous pgvector search interface using the team's shared query vectors."""
from dataclasses import dataclass
import numpy as np


@dataclass(frozen=True)
class SearchFilters:
    max_price: int | None = None
    in_stock: bool | None = None
    category: str | None = None
    min_price: int | None = None

    def validate(self):
        if self.min_price is not None:
            if isinstance(self.min_price, bool) or not isinstance(self.min_price, int) or not 1 <= self.min_price <= 2**31 - 1:
                raise ValueError("min_price must be a positive int32 in USD cents")
        if self.max_price is not None:
            if isinstance(self.max_price, bool) or not isinstance(self.max_price, int) or not 1 <= self.max_price <= 2**31 - 1:
                raise ValueError("max_price must be a positive int32 in USD cents")
            if self.min_price is not None and self.min_price > self.max_price:
                raise ValueError("min_price must be less than or equal to max_price")
        if self.in_stock is not None and not isinstance(self.in_stock, bool):
            raise ValueError("in_stock must be boolean or None")
        if self.category is not None and (not isinstance(self.category, str) or not self.category.strip()):
            raise ValueError("category must be a nonblank string")

    def sql(self):
        self.validate()
        clauses, values = [], []
        if self.min_price is not None:
            clauses.append("price >= %s")
            values.append(self.min_price)
        if self.max_price is not None:
            clauses.append("price <= %s")
            values.append(self.max_price)
        if self.in_stock is not None:
            clauses.append("stock > 0" if self.in_stock else "stock = 0")
        if self.category is not None:
            clauses.append("category = %s")
            values.append(self.category)
        return (" AND ".join(clauses) or "TRUE"), values


def validate_search(query_vector, k, mode):
    if isinstance(k, bool) or not isinstance(k, int) or not 1 <= k <= 1000:
        raise ValueError("k must be an integer between 1 and 1000")
    if mode not in ("exact", "ann"):
        raise ValueError("mode must be exact or ann")
    vector = np.asarray(query_vector, dtype=np.float32)
    if vector.shape != (384,) or not np.isfinite(vector).all():
        raise ValueError("query_vector must contain 384 finite values")
    if not np.isclose(np.linalg.norm(vector), 1.0, atol=1e-5):
        raise ValueError("query_vector must be L2 normalized")
    return vector


def _search(conn, query_vector, filters=None, *, k=10, mode="exact",
            ef_search=40, iterative_scan="off", hnsw_only=False, explain=False):
    """Return product_id, distance, score. Requires an idle autocommit connection.

    Exact mode materializes filtered products before sorting, preventing HNSW
    from becoming the ground truth. ANN allows the planner to select a plan;
    inspect EXPLAIN when claiming an HNSW measurement.
    """
    from psycopg.pq import TransactionStatus

    if not conn.autocommit or conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("Use an idle autocommit connection for isolated search settings")
    vector = validate_search(query_vector, k, mode)
    if iterative_scan not in ("off", "strict_order", "relaxed_order"):
        raise ValueError("Invalid iterative_scan")
    if isinstance(ef_search, bool) or not isinstance(ef_search, int) or not 1 <= ef_search <= 1000:
        raise ValueError("ef_search must be an integer between 1 and 1000")
    where, params = (filters or SearchFilters()).sql()
    where = "embedding IS NOT NULL AND (" + where + ")"
    with conn.transaction():
        if mode == "exact":
            sql = f"""WITH candidates AS MATERIALIZED (
                SELECT product_id, embedding FROM products WHERE {where}
            ) SELECT product_id, embedding <=> %s AS distance FROM candidates
              ORDER BY distance, product_id LIMIT %s"""
            args = [*params, vector, k]
        else:
            conn.execute("SELECT set_config('hnsw.ef_search', %s, true), "
                         "set_config('hnsw.iterative_scan', %s, true)", (str(ef_search), iterative_scan))
            if hnsw_only:
                # Discourage other paths for controlled HNSW experiments.
                # EXPLAIN still verifies which index the planner actually used.
                conn.execute("SET LOCAL enable_seqscan = off")
                conn.execute("SET LOCAL enable_bitmapscan = off")
                conn.execute("SET LOCAL enable_sort = off")
            sql = f"""SELECT product_id, embedding <=> %s AS distance
                      FROM products WHERE {where}
                      ORDER BY embedding <=> %s LIMIT %s"""
            args = [vector, *params, vector, k]
        if explain:
            return conn.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, args).fetchone()[0]
        rows = conn.execute(sql, args).fetchall()
    # relaxed_order can return slightly out-of-order distances.
    return [{"product_id": int(pid), "distance": float(distance), "score": 1.0 - float(distance)}
            for pid, distance in sorted(rows, key=lambda row: (row[1], row[0]))]


class PgvectorSearch:
    """One initialized client per idle autocommit connection; reuse for timing."""

    def __init__(self, conn):
        from pgvector.psycopg import register_vector
        from psycopg.pq import TransactionStatus
        if not conn.autocommit or conn.info.transaction_status != TransactionStatus.IDLE:
            raise ValueError("Use an idle autocommit connection")
        register_vector(conn)
        self.conn = conn

    def search(self, query_vector, filters=None, **options):
        return _search(self.conn, query_vector, filters, **options)

    def explain(self, query_vector, filters=None, **options):
        return _search(self.conn, query_vector, filters, explain=True, **options)


def search(conn, query_vector, filters=None, **options):
    """Convenience wrapper; reuse PgvectorSearch for benchmarks and APIs."""
    return PgvectorSearch(conn).search(query_vector, filters, **options)

