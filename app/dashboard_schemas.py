"""Contracts for the separate comparison dashboard; catalog schemas stay unchanged."""
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas import Embedding, Price, ProductText, VectorSearchResponse


class ComparisonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: Annotated[ProductText, Field(max_length=1000)] | None = None
    vector: Embedding | None = None
    mode: Literal["exact", "ann"] = "ann"
    k: Annotated[int, Field(strict=True, ge=1, le=100)] = 10
    ef_search: Annotated[int, Field(strict=True, ge=1, le=1000)] = 100
    category: ProductText | None = None
    min_price: Price | None = None
    max_price: Price | None = None
    in_stock: Annotated[bool, Field(strict=True)] | None = None

    @model_validator(mode="after")
    def validate_input(self) -> Self:
        if (self.query is None) == (self.vector is None):
            raise ValueError("Provide exactly one of query or vector.")
        if self.min_price is not None and self.max_price is not None and self.min_price > self.max_price:
            raise ValueError("min_price must be less than or equal to max_price.")
        return self


class EngineComparison(BaseModel):
    engine: Literal["qdrant", "pgvector"]
    result: VectorSearchResponse | None = None
    error: str | None = None


class SearchBenchmarkMetric(BaseModel):
    engine: Literal["qdrant", "pgvector"]
    search_p95_ms: float | None = None
    recall_at_10: float | None = None
    samples: int


class SearchBenchmark(BaseModel):
    repeats: int
    reference_count: int | None = None
    error: str | None = None
    metrics: list[SearchBenchmarkMetric]


class ComparisonResponse(BaseModel):
    mode: Literal["exact", "ann"]
    k: int
    encode_ms: float
    total_ms: float
    execution_order: list[Literal["qdrant", "pgvector"]]
    results: list[EngineComparison]
    benchmark: SearchBenchmark
