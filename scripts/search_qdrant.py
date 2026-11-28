"""Run Qdrant filter search with the shared query vectors."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path

import numpy as np
import psycopg
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import ApiException
from sqlalchemy.exc import ArgumentError

from app.db import database_url
from scripts.search_pgvector import PgvectorSearch, SearchFilters, validate_search


DEFAULT_COLLECTION = "products"


def open_qdrant():
    default_url = f"http://127.0.0.1:{os.environ.get('QDRANT_PORT', '6333')}"
    return QdrantClient(url=os.environ.get("QDRANT_URL") or default_url, timeout=10)


def payload_filter(filters):
    filters.validate()
    conditions = []
    if filters.min_price is not None or filters.max_price is not None:
        conditions.append(models.FieldCondition(
            key="price", range=models.Range(gte=filters.min_price, lte=filters.max_price),
        ))
    if filters.in_stock is True:
        conditions.append(models.FieldCondition(key="stock", range=models.Range(gt=0)))
    elif filters.in_stock is False:
        conditions.append(models.FieldCondition(key="stock", match=models.MatchValue(value=0)))
    if filters.category is not None:
        conditions.append(models.FieldCondition(key="category", match=models.MatchValue(value=filters.category)))
    return models.Filter(must=conditions) if conditions else None


class QdrantSearch:
    def __init__(self, client, collection=DEFAULT_COLLECTION):
        self.client = client
        self.collection = collection

    def count(self, filters=None):
        return self.client.count(self.collection, count_filter=payload_filter(filters or SearchFilters()),
                                 exact=True).count

    def search(self, query_vector, filters=None, *, k=10, mode="exact", hnsw_ef=None):
        vector = validate_search(query_vector, k, mode)
        if hnsw_ef is not None and (type(hnsw_ef) is not int or hnsw_ef < 1 or mode != "ann"):
            raise ValueError("hnsw_ef must be a positive integer and is only valid in ann mode")
        points = self.client.query_points(
            self.collection, query=vector.tolist(), query_filter=payload_filter(filters or SearchFilters()),
            search_params=models.SearchParams(exact=mode == "exact", hnsw_ef=hnsw_ef),
            limit=k, with_payload=False, with_vectors=False,
        ).points
        # Stabilize the order within the returned set. The backend selects cutoff ties.
        return [{"product_id": point.id, "distance": 1.0 - point.score, "score": point.score}
                for point in sorted(points, key=lambda point: (-point.score, point.id))]


def pgvector_reference(query_vector, filters):
    url = database_url()
    if url is None:
        raise ValueError("Set DATABASE_URL to compare with pgvector.")
    dsn = url.set(drivername="postgresql").render_as_string(hide_password=False)
    where, params = filters.sql()
    with psycopg.connect(dsn, autocommit=True, connect_timeout=10) as conn:
        eligible = conn.execute(
            "SELECT count(*) FROM products WHERE embedding IS NOT NULL AND (" + where + ")", params,
        ).fetchone()[0]
        results = PgvectorSearch(conn).search(query_vector, filters, mode="exact")
    return {"eligible": eligible, "results": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vector-file", type=Path, required=True)
    parser.add_argument("--query-index", type=int, default=0)
    parser.add_argument("--collection", default=DEFAULT_COLLECTION)
    parser.add_argument("--min-price", type=int)
    parser.add_argument("--max-price", type=int)
    parser.add_argument("--in-stock", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--category")
    parser.add_argument("--mode", choices=("exact", "ann"), default="exact")
    parser.add_argument("--hnsw-ef", type=int)
    parser.add_argument("--count", action="store_true", help="Include the exact number of matching points")
    parser.add_argument("--compare-pgvector", action="store_true", help="Compare candidate count and exact Top-10 IDs")
    args = parser.parse_args()
    if args.compare_pgvector and args.mode != "exact":
        parser.error("--compare-pgvector requires exact mode")

    try:
        vectors = np.load(args.vector_file, allow_pickle=False)
        if isinstance(vectors, np.ndarray) and vectors.ndim == 1 and args.query_index == 0:
            vector = vectors
        elif isinstance(vectors, np.ndarray) and vectors.ndim == 2 and 0 <= args.query_index < len(vectors):
            vector = vectors[args.query_index]
        else:
            raise ValueError("Use a query vector or matrix in .npy format and a valid query index.")
        filters = SearchFilters(max_price=args.max_price, in_stock=args.in_stock,
                                category=args.category, min_price=args.min_price)
        with closing(open_qdrant()) as client:
            search = QdrantSearch(client, args.collection)
            result = search.search(vector, filters, mode=args.mode, hnsw_ef=args.hnsw_ef)
            if args.count or args.compare_pgvector:
                result = {"eligible": search.count(filters), "results": result}
        if args.compare_pgvector:
            reference = pgvector_reference(vector, filters)
            result = {
                "qdrant": result,
                "pgvector": reference,
                "same_eligible_count": result["eligible"] == reference["eligible"],
                "same_top_10_ids": ({row["product_id"] for row in result["results"]}
                                    == {row["product_id"] for row in reference["results"]}),
            }
    except (OSError, ValueError, ArgumentError, ApiException, psycopg.Error) as error:
        parser.exit(1, f"Qdrant search failed: {error}\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
