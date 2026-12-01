"""Compose the existing search service without changing either engine."""
from random import SystemRandom
from time import perf_counter

import numpy as np

from app.dashboard_schemas import ComparisonRequest, ComparisonResponse, EngineComparison
from app.schemas import VectorSearchRequest
from app.search import SearchService, SearchUnavailable


def compare_search(service: SearchService, request: ComparisonRequest) -> ComparisonResponse:
    start = perf_counter()
    vector = service.encode(request.query) if request.query is not None else np.asarray(request.vector, dtype=np.float32)
    encoded = perf_counter()
    options = request.model_dump(exclude={"query", "vector"})
    order = ["pgvector", "qdrant"]
    # Sequential calls avoid resource contention; random order avoids always
    # making the same engine go first. This is not a repeatable benchmark.
    SystemRandom().shuffle(order)
    results = {}
    for engine in order:
        try:
            result = service.search(VectorSearchRequest(**options, vector=vector.tolist(), engine=engine))
            results[engine] = EngineComparison(engine=engine, result=result)
        except SearchUnavailable as error:
            results[engine] = EngineComparison(engine=engine, error=str(error))
    return ComparisonResponse(mode=request.mode, k=request.k, encode_ms=(encoded-start)*1000,
                              total_ms=(perf_counter()-start)*1000, execution_order=order,
                              results=[results[e] for e in ("pgvector", "qdrant")])
