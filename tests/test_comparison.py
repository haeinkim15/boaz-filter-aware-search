from unittest.mock import Mock

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.main import app, get_search_service
from app.dashboard_schemas import ComparisonRequest
from app.dashboard_search import compare_search
from app.schemas import SearchTimings, VectorSearchResponse
from app.search import SearchService, SearchUnavailable
from app.schemas import VectorSearchHit
from test_api import READ_PRODUCT


def response(engine):
    return VectorSearchResponse(engine=engine, mode="ann", k=10, items=[],
                                timings=SearchTimings(encode_ms=0, search_ms=1, total_ms=2))


def test_comparison_encodes_once_and_reuses_vector_and_filters():
    service = SearchService(None)
    service.encode = Mock(return_value=np.eye(1, 384, dtype=np.float32)[0])
    service.search = Mock(side_effect=lambda request: response(request.engine))
    result = compare_search(service, ComparisonRequest(query="의자", mode="ann", max_price=5000, in_stock=True))
    service.encode.assert_called_once_with("의자")
    requests = [call.args[0] for call in service.search.call_args_list]
    assert {r.engine for r in requests} == {"pgvector", "qdrant"}
    assert requests[0].vector == requests[1].vector
    assert all(r.query is None and r.max_price == 5000 and r.in_stock is True for r in requests)
    assert [r.engine for r in result.results] == ["pgvector", "qdrant"]
    assert result.total_ms >= result.encode_ms >= 0


def test_partial_failure_preserves_successful_engine():
    service = SearchService(None)
    def search(request):
        if request.engine == "qdrant":
            raise SearchUnavailable("Qdrant unavailable")
        return response(request.engine)
    service.search = Mock(side_effect=search)
    result = compare_search(service, ComparisonRequest(vector=[1.0] + [0.0]*383))
    assert result.results[0].result is not None
    assert result.results[1].error == "Qdrant unavailable"
    assert result.benchmark.metrics[0].samples == 5
    assert result.benchmark.metrics[1].search_p95_ms is None


def test_comparison_route_and_validation(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    service = SearchService(None)
    service.search = Mock(side_effect=lambda request: response(request.engine))
    app.dependency_overrides[get_search_service] = lambda: service
    try:
        with TestClient(app) as client:
            assert client.post("/api/search/compare", json={"vector": [1]+[0]*383}).status_code == 200
            for payload in ({}, {"query": " "}, {"query": "chair", "engine": "qdrant"},
                            {"query": "chair", "min_price": 5001, "max_price": 5000}):
                assert client.post("/api/search/compare", json=payload).status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_encoder_failure_does_not_query_either_engine(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    service = SearchService(None)
    service.encode = Mock(side_effect=SearchUnavailable("모델을 준비할 수 없습니다."))
    service.search = Mock()
    app.dependency_overrides[get_search_service] = lambda: service
    try:
        with TestClient(app) as client:
            result = client.post("/api/search/compare", json={"query": "의자"})
            assert result.status_code == 503
            assert "모델" in result.json()["detail"]
            service.search.assert_not_called()
    finally:
        app.dependency_overrides.clear()


def hit(product_id):
    return VectorSearchHit(**READ_PRODUCT.model_copy(update={"product_id": product_id}).model_dump(), score=.9, distance=.1)


def test_current_query_reference_recall_and_warmup_exclusion():
    service = SearchService(None)
    calls = {"pgvector": 0, "qdrant": 0}
    def search(request):
        result = response(request.engine)
        if request.mode == "exact":
            return result.model_copy(update={"items": [hit(7), hit(8)]})
        calls[request.engine] += 1
        timing = 9999 if calls[request.engine] == 1 else (calls[request.engine] - 1) * 10
        return result.model_copy(update={"items": [hit(7), hit(8)] if request.engine == "pgvector" else [hit(7)],
                                         "timings": SearchTimings(encode_ms=0, search_ms=timing, total_ms=timing)})
    service.search = Mock(side_effect=search)
    result = compare_search(service, ComparisonRequest(vector=[1.0]+[0.0]*383))
    assert calls == {"pgvector": 6, "qdrant": 6}
    assert result.benchmark.reference_count == 2
    assert [m.search_p95_ms for m in result.benchmark.metrics] == [48, 48]
    assert [m.recall_at_10 for m in result.benchmark.metrics] == [1, .5]


def test_new_query_and_filter_generate_new_measurements():
    service = SearchService(None)
    service.encode = Mock(side_effect=lambda query: np.eye(2, 384, dtype=np.float32)[0 if query == "chair" else 1])
    def search(request):
        first = request.vector[0] == 1
        result = response(request.engine)
        return result.model_copy(update={"items": [hit(7 if first else 8)],
            "timings": SearchTimings(encode_ms=0, search_ms=2 if first else 8, total_ms=10)})
    service.search = Mock(side_effect=search)
    first = compare_search(service, ComparisonRequest(query="chair", max_price=5000))
    second = compare_search(service, ComparisonRequest(query="tent", max_price=1000))
    assert first.benchmark.metrics[0].search_p95_ms == 2
    assert second.benchmark.metrics[0].search_p95_ms == 8
    assert second.results[0].result.items[0].product_id == 8
    assert service.search.call_args.args[0].max_price == 1000
    assert service.encode.call_count == 2


def test_empty_reference_is_not_reported_as_perfect_recall():
    service = SearchService(None)
    service.search = Mock(side_effect=lambda request: response(request.engine))
    result = compare_search(service, ComparisonRequest(vector=[1.0]+[0.0]*383))
    assert result.benchmark.reference_count == 0
    assert all(metric.recall_at_10 is None for metric in result.benchmark.metrics)


def test_catalog_change_invalidates_measurement(monkeypatch):
    service = SearchService(None)
    service.search = Mock(side_effect=lambda request: response(request.engine))
    versions = iter([(1000, "before"), (1000, "after")])
    monkeypatch.setattr("app.dashboard_search.catalog_version", lambda engine: next(versions))
    result = compare_search(service, ComparisonRequest(vector=[1.0]+[0.0]*383))
    assert "변경" in result.benchmark.error
    assert all(metric.search_p95_ms is None and metric.recall_at_10 is None for metric in result.benchmark.metrics)
