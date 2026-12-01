"""Compose the existing search service without changing either engine."""
from random import SystemRandom
from time import perf_counter

import numpy as np
from sqlalchemy import text

from app.dashboard_schemas import ComparisonRequest, ComparisonResponse, EngineComparison
from app.dashboard_schemas import SearchBenchmark, SearchBenchmarkMetric
from app.schemas import VectorSearchRequest
from app.search import SearchService, SearchUnavailable
from scripts.benchmark_metrics import recall_at_k


def catalog_version(engine):
    if engine is None:
        return None
    with engine.connect() as conn:
        return tuple(conn.execute(text("SELECT count(*), md5(string_agg(product_id::text || ':' || xmin::text, ',' ORDER BY product_id)) FROM products WHERE embedding IS NOT NULL")).one())


def compare_search(service: SearchService, request: ComparisonRequest) -> ComparisonResponse:
    version = catalog_version(service.engine)
    start = perf_counter()
    vector = service.encode(request.query) if request.query is not None else np.asarray(request.vector, dtype=np.float32)
    encoded = perf_counter()
    options = request.model_dump(exclude={"query", "vector"})
    order = ["pgvector", "qdrant"]
    # The exact reference and unmeasured warmups use this same live query/vector.
    # No saved query set or benchmark file is involved.
    reference = None
    reference_error = None
    try:
        truth = service.search(VectorSearchRequest(**{**options, "mode": "exact", "k": 10}, vector=vector.tolist(), engine="pgvector"))
        if truth.unavailable_count:
            raise SearchUnavailable("기준 검색의 상품 상태가 변경되어 Recall을 계산할 수 없습니다.")
        reference = [item.product_id for item in truth.items]
    except SearchUnavailable as error:
        reference_error = str(error)
    SystemRandom().shuffle(order)
    results = {}
    errors = {}
    samples = {e: [] for e in order}
    recalls = {e: [] for e in order}
    for engine in order:
        try:
            service.search(VectorSearchRequest(**options, vector=vector.tolist(), engine=engine))
        except SearchUnavailable as error:
            errors[engine] = str(error)
    for _ in range(5):
        SystemRandom().shuffle(order)
        for engine in order:
            if engine in errors:
                continue
            try:
                result = service.search(VectorSearchRequest(**options, vector=vector.tolist(), engine=engine))
                if result.unavailable_count:
                    raise SearchUnavailable("측정 도중 상품 상태가 변경되었습니다. 다시 실행하세요.")
                samples[engine].append(result.timings.search_ms)
                if reference is not None:
                    recall = recall_at_k([item.product_id for item in result.items[:10]], reference)
                    if recall is not None:
                        recalls[engine].append(recall)
                results[engine] = result
            except SearchUnavailable as error:
                errors[engine] = str(error)
    unchanged = catalog_version(service.engine) == version
    if not unchanged:
        reference_error = "측정 중 상품 데이터가 변경되었습니다. 다시 실행하세요."
    metrics = [SearchBenchmarkMetric(engine=e, samples=len(samples[e]),
                    search_p95_ms=float(np.percentile(samples[e], 95)) if unchanged and len(samples[e]) == 5 and e not in errors else None,
                    recall_at_10=float(np.mean(recalls[e])) if unchanged and len(samples[e]) == 5 and recalls[e] and e not in errors else None)
               for e in ("pgvector", "qdrant")]
    return ComparisonResponse(mode=request.mode, k=request.k, encode_ms=(encoded-start)*1000,
                              total_ms=(perf_counter()-start)*1000, execution_order=order,
                              results=[EngineComparison(engine=e, result=results.get(e) if e not in errors else None, error=errors.get(e)) for e in ("pgvector", "qdrant")],
                              benchmark=SearchBenchmark(repeats=5, reference_count=len(reference) if reference is not None else None,
                                                        error=reference_error, metrics=metrics))
