import json
import os
import sys
from contextlib import closing
from uuid import uuid4

import numpy as np
import pytest
from qdrant_client import QdrantClient, models

from scripts import search_qdrant
from scripts.search_pgvector import SearchFilters
from scripts.search_qdrant import QdrantSearch
from scripts.seed_qdrant import PAYLOAD_INDEXES, seed_collection


@pytest.fixture
def collection():
    url = os.environ.get("QDRANT_TEST_URL")
    name = "products_test_" + uuid4().hex
    with closing(QdrantClient(url=url, timeout=10) if url else QdrantClient(":memory:")) as client:
        try:
            yield client, name
        finally:
            if client.collection_exists(name):
                client.delete_collection(name)


@pytest.mark.filterwarnings("ignore:Payload indexes have no effect in the local Qdrant:UserWarning")
def test_seed_and_filter_search(collection):
    client, name = collection
    embeddings = np.eye(5, 384, dtype=np.float32)
    rows = [dict(product_id=pid, price=price, stock=stock, category=category, embedding=vector)
            for (pid, price, stock, category), vector in zip(
                [(2, 1000, 3, "Tents"), (5, 5000, 1, "Tents"), (9, 2500, 0, "Tents"),
                 (11, 2500, 1, "tents"), (20, 5001, 1, "Tents")], embeddings, strict=True)]
    seed_collection(client, name, rows[:2])
    seed_collection(client, name, rows)
    seed_collection(client, name, rows)

    points, _ = client.scroll(name, limit=len(rows), with_payload=True)
    assert [(point.id, point.payload) for point in points] == [
        (row["product_id"], {field: row[field] for field in PAYLOAD_INDEXES}) for row in rows
    ]
    if os.environ.get("QDRANT_TEST_URL"):
        indexes = client.get_collection(name).payload_schema
        assert {field: info.data_type.value for field, info in indexes.items()} == {
            field: schema.value for field, schema in PAYLOAD_INDEXES.items()
        }

    search = QdrantSearch(client, name)
    assert search.count() == len(rows)
    filters = SearchFilters(min_price=1000, max_price=5000, in_stock=True, category="Tents")
    assert search.count(filters) == 2
    results = search.search(embeddings[0], filters)
    assert results == [{"product_id": 2, "distance": 0.0, "score": 1.0},
                       {"product_id": 5, "distance": 1.0, "score": 0.0}]
    assert search.search(embeddings[0], filters, mode="ann", hnsw_ef=100) == results
    assert [row["product_id"] for row in search.search(embeddings[0], SearchFilters(in_stock=False))] == [9]
    assert search.search(embeddings[0], SearchFilters(category="Missing")) == []
    with pytest.raises(ValueError, match="positive int32"):
        search.search(embeddings[0], SearchFilters(max_price=0))
    with pytest.raises(ValueError, match="other product IDs"):
        seed_collection(client, name, rows[:2])
    assert search.count() == len(rows)


def test_seed_rejects_incompatible_collection(collection):
    client, name = collection
    client.create_collection(name, vectors_config=models.VectorParams(size=3, distance=models.Distance.COSINE))
    with pytest.raises(ValueError, match="384-dimensional cosine"):
        seed_collection(client, name, [])


@pytest.mark.filterwarnings("ignore:Payload indexes have no effect in the local Qdrant:UserWarning")
def test_cli_compares_same_query_and_filters(monkeypatch, tmp_path, capsys):
    vector = np.eye(1, 384, dtype=np.float32)[0]
    path = tmp_path / "query.npy"
    np.save(path, vector)
    with closing(QdrantClient(":memory:")) as client:
        seed_collection(client, "products", [
            dict(product_id=2, price=5000, stock=1, category="Tents", embedding=vector),
        ])
        monkeypatch.setattr(search_qdrant, "open_qdrant", lambda: client)

        def reference(query_vector, filters):
            np.testing.assert_array_equal(query_vector, vector)
            assert filters == SearchFilters(max_price=5000, in_stock=True, category="Tents")
            return {"eligible": 1, "results": [{"product_id": 2, "score": 1.0, "distance": 0.0}]}

        monkeypatch.setattr(search_qdrant, "pgvector_reference", reference)
        monkeypatch.setattr(sys, "argv", ["search_qdrant", "--vector-file", str(path), "--max-price", "5000",
                                           "--in-stock", "--category", "Tents", "--compare-pgvector"])
        search_qdrant.main()

    report = json.loads(capsys.readouterr().out)
    assert report["same_eligible_count"]
    assert report["same_top_10_ids"]
