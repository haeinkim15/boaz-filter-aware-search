from datetime import datetime, timezone
from typing import Annotated, Literal, Self

import numpy as np
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_serializer,
    model_validator,
    with_config,
)
from typing_extensions import TypedDict

from scripts.product_rules import POSTGRES_INT_MAX, category_from_path

EMBEDDING_DIMENSION = 384


def check_text(value: str) -> str:
    if "\0" in value:
        raise ValueError("Text must not contain a null character.")
    return value


ProductText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1), AfterValidator(check_text)]
ProductID = Annotated[int, Field(ge=1, le=POSTGRES_INT_MAX)]
Price = Annotated[int, Field(strict=True, ge=1, le=POSTGRES_INT_MAX)]
Stock = Annotated[int, Field(strict=True, ge=0, le=POSTGRES_INT_MAX)]
VectorElement = Annotated[float, Field(strict=True, allow_inf_nan=False)]


def is_normalized(vectors: np.ndarray) -> bool:
    with np.errstate(over="ignore", invalid="ignore"):
        return bool(np.isfinite(vectors).all() and np.allclose(np.linalg.norm(vectors, axis=-1), 1.0, atol=1e-5))


def validate_embedding(values: list[float]) -> list[float]:
    # Validate at the same precision used by pgvector and the dataset bundle.
    with np.errstate(over="ignore"):
        vector = np.asarray(values, dtype=np.float32)
    if not is_normalized(vector):
        raise ValueError("Embedding must be a finite, L2-normalized float32 vector.")
    return values


Embedding = Annotated[
    list[VectorElement],
    Field(min_length=EMBEDDING_DIMENSION, max_length=EMBEDDING_DIMENSION),
    AfterValidator(validate_embedding),
]


class ProductFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: Annotated[ProductID, Field(strict=True)]
    parent_asin: ProductText
    name: ProductText
    description: ProductText
    price: Price
    stock: Stock
    category_path: Annotated[list[ProductText], Field(min_length=1)]

    def insert_values(self) -> dict:
        return {**self.model_dump(), "category": category_from_path(self.category_path)}


class ProductCreate(ProductFields):
    embedding: Embedding | None = None


@with_config(ConfigDict(extra="forbid"))
class ProductPatch(TypedDict, total=False):
    price: Price
    stock: Stock


def require_update(values: ProductPatch) -> ProductPatch:
    if not values:
        raise ValueError("Provide price, stock, or both.")
    return values


class ProductFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: ProductText | None = None
    min_price: Annotated[int, Field(ge=1, le=POSTGRES_INT_MAX)] | None = None
    max_price: Annotated[int, Field(ge=1, le=POSTGRES_INT_MAX)] | None = None
    in_stock: bool | None = None
    limit: Annotated[int, Field(ge=1, le=100)] = 20
    offset: Annotated[int, Field(ge=0, le=POSTGRES_INT_MAX)] = 0

    @model_validator(mode="after")
    def check_price_range(self) -> Self:
        if self.min_price is not None and self.max_price is not None and self.min_price > self.max_price:
            raise ValueError("min_price must be less than or equal to max_price.")
        return self


class ProductRead(BaseModel):
    product_id: int
    parent_asin: str
    name: str
    description: str
    price: int
    stock: int
    category: str
    category_path: list[str]
    has_embedding: bool
    updated_at: datetime
    embedding_status: Literal["pending", "running", "ready", "failed"] = "pending"
    qdrant_status: Literal["waiting_embedding", "pending", "running", "ready", "failed"] = "waiting_embedding"

    @field_serializer("updated_at", when_used="json")
    def serialize_updated_at(self, value: datetime) -> str:
        return value.astimezone(timezone.utc).isoformat()


class ProductPage(BaseModel):
    items: list[ProductRead]
    limit: int
    offset: int
    has_more: bool


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: Annotated[ProductText, Field(max_length=1000)] | None = None
    vector: Embedding | None = None
    mode: Literal["exact", "ann"] = "exact"
    k: Annotated[int, Field(strict=True, ge=1, le=100)] = 10
    ef_search: Annotated[int, Field(strict=True, ge=1, le=1000)] = 100
    category: ProductText | None = None
    min_price: Price | None = None
    max_price: Price | None = None
    in_stock: Annotated[bool, Field(strict=True)] | None = None

    @model_validator(mode="after")
    def check_search(self) -> Self:
        if (self.query is None) == (self.vector is None):
            raise ValueError("Provide exactly one of query or vector.")
        if self.min_price is not None and self.max_price is not None and self.min_price > self.max_price:
            raise ValueError("min_price must be less than or equal to max_price.")
        return self


class VectorSearchRequest(SearchInput):
    engine: Literal["qdrant", "pgvector"] = "qdrant"


class ComparisonRequest(SearchInput):
    pass


class VectorSearchHit(ProductRead):
    score: float
    distance: float


class SearchTimings(BaseModel):
    encode_ms: float
    search_ms: float
    total_ms: float


class VectorSearchResponse(BaseModel):
    engine: Literal["qdrant", "pgvector"]
    mode: Literal["exact", "ann"]
    k: int
    items: list[VectorSearchHit]
    unavailable_count: int = 0
    timings: SearchTimings


class EngineComparison(BaseModel):
    engine: Literal["qdrant", "pgvector"]
    result: VectorSearchResponse | None = None
    error: str | None = None


class ComparisonResponse(BaseModel):
    mode: Literal["exact", "ann"]
    k: int
    encode_ms: float
    total_ms: float
    execution_order: list[Literal["qdrant", "pgvector"]]
    results: list[EngineComparison]
