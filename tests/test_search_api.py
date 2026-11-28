"""Search contracts and actual Qdrant filtering without a model download or DB."""

from datetime import datetime, timezone
from unittest.mock import Mock
import warnings

import numpy as np
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import ResponseHandlingException

from app import search
from app.main import app, get_search_service
from app.schemas import ProductRead, VectorSearchRequest
from app.search import SearchService
from scripts.seed_qdrant import seed_collection


@pytest.fixture
def api(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    service = SearchService(None)
    service.products = Mock()
    service._qdrant = QdrantClient(":memory:")
    vectors = np.eye(4, 384, dtype=np.float32)
    rows = [dict(product_id=pid, price=price, stock=stock, category=category, embedding=vector)
            for (pid, price, stock, category), vector in zip(
                [(7, 4999, 3, "Tents"), (2, 5000, 1, "Tents"),
                 (9, 2500, 0, "Tents"), (11, 2500, 1, "Bags")], vectors, strict=True)]
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Payload indexes.*", category=UserWarning)
        seed_collection(service._qdrant, service.collection, rows)
    products = {row["product_id"]: ProductRead(
        **{key: value for key, value in row.items() if key != "embedding"},
        parent_asin=f"ASIN-{row['product_id']}", name=f"Product {row['product_id']}", description="Camping gear",
        category_path=["Sports & Outdoors", "Camping & Hiking", row["category"]],
        has_embedding=True, updated_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
    ) for row in rows}
    # Return deliberately different DB ordering: search rank must win.
    service.products.get_many.side_effect = lambda ids: {pid: products[pid] for pid in sorted(ids) if pid in products}
    encoder_factory = Mock()
    encoder_factory.return_value.encode.return_value = vectors[0]
    monkeypatch.setattr(search, "TextEncoder", encoder_factory)
    app.dependency_overrides[get_search_service] = lambda: service
    try:
        with TestClient(app) as client:
            yield client, service, encoder_factory, products
    finally:
        app.dependency_overrides.clear()
        service.close()


@pytest.mark.parametrize("mode", ["exact", "ann"])
def test_text_search_filters_hydrates_and_preserves_similarity_rank(api, mode):
    client, service, factory, _ = api
    response = client.post("/api/search", json={
        "query": "  가벼운 캠핑 텐트  ", "engine": "qdrant", "mode": mode,
        "min_price": 4999, "max_price": 5000, "category": "Tents", "in_stock": True, "k": 10,
    })
    assert response.status_code == 200
    payload = response.json()
    assert [hit["product_id"] for hit in payload["items"]] == [7, 2]
    assert [hit["score"] for hit in payload["items"]] == [1.0, 0.0]
    assert payload["items"][0]["name"] == "Product 7"
    assert "embedding" not in payload["items"][0]
    assert payload["engine"] == "qdrant" and payload["mode"] == mode
    assert payload["timings"]["total_ms"] >= payload["timings"]["search_ms"] >= 0
    service.products.get_many.assert_called_once_with([7, 2])
    factory.return_value.encode.assert_called_once_with("가벼운 캠핑 텐트")
    assert client.post("/api/search", json={"query": "second query"}).status_code == 200
    factory.assert_called_once()


def test_supplied_vector_needs_no_text_model_and_supports_out_of_stock(api):
    client, _, factory, _ = api
    response = client.post("/api/search", json={"vector": [1] + [0] * 383, "in_stock": False})
    assert response.status_code == 200
    assert [hit["product_id"] for hit in response.json()["items"]] == [9]
    factory.assert_not_called()


def test_empty_and_deleted_results_are_reported(api):
    client, _, _, products = api
    assert client.post("/api/search", json={"query": "tent", "category": "Missing"}).json()["items"] == []
    del products[7]
    response = client.post("/api/search", json={"query": "tent", "k": 1})
    assert response.json()["items"] == []
    assert response.json()["unavailable_count"] == 1


@pytest.mark.parametrize("body", [
    {}, {"query": " "}, {"query": "x", "vector": [1] + [0] * 383}, {"vector": [1, 0]},
    {"vector": [0] * 384}, {"query": "x", "k": 101}, {"query": "x", "ef_search": 0},
    {"query": "x", "engine": "unknown"}, {"query": "x", "mode": "unknown"},
    {"query": "x", "min_price": 5000, "max_price": 4999}, {"query": "x", "in_stock": "false"},
    {"query": "x", "unused": True}, {"query": "x" * 1001},
])
def test_invalid_request_does_not_run_the_model(api, body):
    client, service, factory, _ = api
    assert client.post("/api/search", json=body).status_code == 422
    factory.assert_not_called()
    service.products.get_many.assert_not_called()


def test_missing_model_or_unavailable_qdrant_returns_actionable_503(api):
    client, service, factory, _ = api
    factory.side_effect = ModuleNotFoundError("sentence_transformers")
    response = client.post("/api/search", json={"query": "tent"})
    assert response.status_code == 503
    assert "모델" in response.json()["detail"]
    service._qdrant.close()
    service._qdrant = Mock()
    service._qdrant.query_points.side_effect = ResponseHandlingException(OSError("offline"))
    response = client.post("/api/search", json={"vector": [1] + [0] * 383})
    assert response.status_code == 503
    assert "Qdrant" in response.json()["detail"]


def test_search_without_database_has_503_instead_of_startup_failure(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with TestClient(app) as client:
        assert client.post("/api/search", json={"query": "tent"}).status_code == 503
