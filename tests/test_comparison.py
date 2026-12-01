from unittest.mock import Mock

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.main import app, get_search_service
from app.dashboard_schemas import ComparisonRequest
from app.dashboard_search import compare_search
from app.schemas import SearchTimings, VectorSearchResponse
from app.search import SearchService, SearchUnavailable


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
