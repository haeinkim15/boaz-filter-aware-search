from __future__ import annotations

from sqlalchemy import ARRAY, Column, DateTime, Integer, MetaData, Table, Text, case, delete, func, insert, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from pgvector.sqlalchemy import VECTOR

from app.schemas import EMBEDDING_DIMENSION, ProductCreate, ProductFilters, ProductPage, ProductPatch, ProductRead
from app.jobs import embedding_jobs, qdrant_sync_jobs

products = Table(
    "products",
    MetaData(),
    Column("product_id", Integer, primary_key=True, autoincrement=False),
    Column("parent_asin", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("description", Text, nullable=False),
    Column("price", Integer, nullable=False),
    Column("stock", Integer, nullable=False),
    Column("category", Text, nullable=False),
    Column("category_path", ARRAY(Text), nullable=False),
    Column("embedding", VECTOR(EMBEDDING_DIMENSION)),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

product_columns = (
    products.c.product_id,
    products.c.parent_asin,
    products.c.name,
    products.c.description,
    products.c.price,
    products.c.stock,
    products.c.category,
    products.c.category_path,
    products.c.embedding.is_not(None).label("has_embedding"),
    products.c.updated_at,
    case(
        (products.c.embedding.is_not(None), "ready"),
        else_=func.coalesce(select(embedding_jobs.c.status).where(
            embedding_jobs.c.product_id == products.c.product_id,
        ).correlate(products).scalar_subquery(), "pending"),
    ).label("embedding_status"),
    case(
        (products.c.embedding.is_(None), "waiting_embedding"),
        else_=func.coalesce(select(case(
            (qdrant_sync_jobs.c.status == "done", "ready"), else_=qdrant_sync_jobs.c.status,
        )).where(qdrant_sync_jobs.c.product_id == products.c.product_id)
          .correlate(products).scalar_subquery(), "pending"),
    ).label("qdrant_status"),
)


def select_products(filters: ProductFilters):
    query = select(*product_columns)
    if filters.category is not None:
        query = query.where(products.c.category == filters.category)
    if filters.min_price is not None:
        query = query.where(products.c.price >= filters.min_price)
    if filters.max_price is not None:
        query = query.where(products.c.price <= filters.max_price)
    if filters.in_stock is not None:
        stock_filter = products.c.stock > 0 if filters.in_stock else products.c.stock == 0
        query = query.where(stock_filter)
    return query.order_by(products.c.product_id).limit(filters.limit + 1).offset(filters.offset)


class ProductConflict(Exception):
    pass


class ProductRepository:
    def __init__(self, engine: Engine):
        self.engine = engine

    def list_category_paths(self) -> list[list[str]]:
        statement = (
            select(products.c.category_path)
            .where(products.c.product_id < 900000000)
            .distinct()
            .order_by(products.c.category_path)
        )

        with self.engine.connect() as connection:
            return [
                list(path)
                for path in connection.execute(statement).scalars()
            ]    
        
    def list_categories(self) -> list[str]:
        statement = (
            select(products.c.category)
            .distinct()
            .order_by(products.c.category)
        )

        with self.engine.connect() as connection:
            return list(connection.execute(statement).scalars())
            
    def create(self, data: ProductCreate) -> ProductRead:
        statement = insert(products).values(
            data.insert_values()
        )

        try:
            with self.engine.begin() as connection:

                # 1. 신규 상품 저장
                connection.execute(statement)

                # 2. 저장한 상품의 상태를 별도로 조회
                query = select(*product_columns).where(
                    products.c.product_id == data.product_id
                )

                row = connection.execute(
                    query
                ).mappings().one()

                # 3. API 응답 데이터 검증
                return ProductRead.model_validate(row)

        except IntegrityError as error:
            if getattr(error.orig, "sqlstate", None) == "23505":
                raise ProductConflict(
                    "A product with this ID or parent ASIN already exists."
                ) from error
            raise    

    def list(self, filters: ProductFilters) -> ProductPage:
        with self.engine.connect() as connection:
            rows = connection.execute(select_products(filters)).mappings().all()
        return ProductPage(
            items=[ProductRead.model_validate(row) for row in rows[:filters.limit]],
            limit=filters.limit,
            offset=filters.offset,
            has_more=len(rows) > filters.limit,
        )

    def get(self, product_id: int) -> ProductRead | None:
        statement = select(*product_columns).where(products.c.product_id == product_id)
        with self.engine.connect() as connection:
            row = connection.execute(statement).mappings().one_or_none()
        return ProductRead.model_validate(row) if row is not None else None

    def get_many(self, product_ids: list[int]) -> dict[int, ProductRead]:
        if not product_ids:
            return {}
        statement = select(*product_columns).where(products.c.product_id.in_(product_ids))
        with self.engine.connect() as connection:
            rows = connection.execute(statement).mappings().all()
        return {row["product_id"]: ProductRead.model_validate(row) for row in rows}

    def update(self, product_id: int, changes: ProductPatch) -> ProductRead | None:
        statement = (
            update(products)
            .where(products.c.product_id == product_id)
            .values(changes)
            .returning(*product_columns)
        )
        with self.engine.begin() as connection:
            row = connection.execute(statement).mappings().one_or_none()
            return ProductRead.model_validate(row) if row is not None else None

    def delete(self, product_id: int) -> bool:
        statement = delete(products).where(products.c.product_id == product_id).returning(products.c.product_id)
        try:
            with self.engine.begin() as connection:
                return connection.execute(statement).scalar_one_or_none() is not None
        except IntegrityError as error:
            if getattr(error.orig, "sqlstate", None) == "23503":
                raise ProductConflict("A product with change history cannot be deleted.") from error
            raise
