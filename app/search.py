"""Web search using the same encoder, filters and search engines as the CLIs."""

import os
from random import SystemRandom
from threading import Lock
from time import perf_counter

import numpy as np
import psycopg
from qdrant_client.http.exceptions import ApiException
from sqlalchemy.exc import SQLAlchemyError

from app.products import ProductRepository
from app.schemas import SearchTimings, VectorSearchHit, VectorSearchRequest, VectorSearchResponse
from app.schemas import ComparisonRequest, ComparisonResponse, EngineComparison
from scripts.query_encoder import TextEncoder
from scripts.search_pgvector import PgvectorSearch, SearchFilters, validate_search
from scripts.search_qdrant import DEFAULT_COLLECTION, QdrantSearch, open_qdrant


class SearchUnavailable(Exception):
    pass


class SearchService:
    def __init__(self, engine):
        self.engine = engine
        self.products = ProductRepository(engine)
        self.collection = os.environ.get("QDRANT_COLLECTION") or DEFAULT_COLLECTION
        self._encoder = None
        self._qdrant = None
        self._encoder_lock = Lock()
        self._client_lock = Lock()

    def close(self):
        if self._qdrant is not None:
            self._qdrant.close()

    def compare(self, request: ComparisonRequest) -> ComparisonResponse:
        start = perf_counter()
        vector = self.encode(request.query) if request.query is not None else np.asarray(request.vector, dtype=np.float32)
        encoded = perf_counter()
        options = request.model_dump(exclude={"query", "vector"})
        order = ["pgvector", "qdrant"]
        # Sequential calls avoid competing for resources. Randomize which engine
        # goes first; a single comparison is an observation, not a benchmark.
        SystemRandom().shuffle(order)
        results = {}
        for engine in order:
            try:
                result = self.search(VectorSearchRequest(**options, vector=vector.tolist(), engine=engine))
                results[engine] = EngineComparison(engine=engine, result=result)
            except SearchUnavailable as error:
                results[engine] = EngineComparison(engine=engine, error=str(error))
        return ComparisonResponse(mode=request.mode, k=request.k, encode_ms=(encoded-start)*1000,
                                  total_ms=(perf_counter()-start)*1000, execution_order=order,
                                  results=[results[e] for e in ("pgvector", "qdrant")])

    def encode(self, text):
        # Load once, and serialize access to the shared model and its query cache.
        with self._encoder_lock:
            try:
                if self._encoder is None:
                    self._encoder = TextEncoder()
                vector = self._encoder.encode(text)
                return validate_search(vector, 10, "exact")
            except (ImportError, OSError, RuntimeError, ValueError) as error:
                raise SearchUnavailable(
                    "텍스트 검색 모델을 준비할 수 없습니다. 서버의 모델 설치와 다운로드 상태를 확인하세요."
                ) from error

    def _qdrant_search(self, vector, filters, request):
        try:
            with self._client_lock:
                if self._qdrant is None:
                    self._qdrant = open_qdrant()
            return QdrantSearch(self._qdrant, self.collection).search(
                vector, filters, k=request.k, mode=request.mode,
                hnsw_ef=request.ef_search if request.mode == "ann" else None,
            )
        except (ApiException, OSError) as error:
            raise SearchUnavailable("Qdrant를 조회할 수 없습니다. 서버 실행과 컬렉션 적재 상태를 확인하세요.") from error

    def search(self, request: VectorSearchRequest) -> VectorSearchResponse:
        start = perf_counter()
        vector = self.encode(request.query) if request.query is not None else np.asarray(request.vector, dtype=np.float32)
        encoded = perf_counter()
        filters = SearchFilters(
            min_price=request.min_price, max_price=request.max_price,
            in_stock=request.in_stock, category=request.category,
        )
        try:
            if request.engine == "qdrant":
                hits = self._qdrant_search(vector, filters, request)
            else:
                # SQLAlchemy restores the pooled connection's isolation level on close.
                with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                    hits = PgvectorSearch(connection.connection.driver_connection).search(
                        vector, filters, k=request.k, mode=request.mode,
                        ef_search=request.ef_search, iterative_scan="strict_order",
                    )
            searched = perf_counter()
            products = self.products.get_many([hit["product_id"] for hit in hits])
        except (psycopg.Error, SQLAlchemyError) as error:
            raise SearchUnavailable("PostgreSQL을 조회할 수 없습니다. DB 연결과 마이그레이션 상태를 확인하세요.") from error
        # Hydrate in one query, preserving the search engine's ranking. Deleted
        # products can still have stale Qdrant points until synchronization exists.
        items = [VectorSearchHit(**products[hit["product_id"]].model_dump(),
                                 score=hit["score"], distance=hit["distance"])
                 for hit in hits if hit["product_id"] in products]
        return VectorSearchResponse(
            engine=request.engine, mode=request.mode, k=request.k, items=items,
            unavailable_count=len(hits) - len(items),
            timings=SearchTimings(encode_ms=(encoded - start) * 1000,
                                  search_ms=(searched - encoded) * 1000,
                                  total_ms=(perf_counter() - start) * 1000),
        )
