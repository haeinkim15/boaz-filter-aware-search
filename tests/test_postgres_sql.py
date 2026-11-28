from io import StringIO
import re
from unittest.mock import MagicMock

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from app.products import ProductConflict, ProductRepository, select_products
from app.schemas import ProductCreate, ProductFilters


def test_filters_compile_to_bound_postgres_sql():
    filters = ProductFilters(category="Tents", min_price=500, max_price=5000, in_stock=False, limit=2, offset=4)
    query = select_products(filters).compile(dialect=postgresql.dialect())

    assert "products.category = %(category_1)s" in query.string
    assert "products.price >= %(price_1)s AND products.price <= %(price_2)s" in query.string
    assert "products.stock = %(stock_1)s" in query.string
    assert "ORDER BY products.product_id" in query.string
    assert {key: query.params[key] for key in ("category_1", "price_1", "price_2", "stock_1")} == {
        "category_1": "Tents", "price_1": 500, "price_2": 5000, "stock_1": 0,
    }
    pagination = re.search(r"LIMIT %\((\w+)\)s\s+OFFSET %\((\w+)\)s", query.string)
    assert pagination and [query.params[key] for key in pagination.groups()] == [3, 4]
    assert "products.stock >" in str(select_products(ProductFilters(in_stock=True)))
    assert select_products(ProductFilters()).whereclause is None


def test_postgres_conflicts_are_mapped_from_sqlstate():
    class DuplicateKey(Exception):
        sqlstate = "23505"

    class ReferencedProduct(Exception):
        sqlstate = "23503"

    engine = MagicMock()
    execute = engine.begin.return_value.__enter__.return_value.execute
    repo = ProductRepository(engine)
    product = ProductCreate(product_id=7, parent_asin="ID-7", name="Tent", description="Demo", price=4999, stock=0,
                            category_path=["Tents"])

    execute.side_effect = IntegrityError("INSERT", {}, DuplicateKey())
    with pytest.raises(ProductConflict, match="already exists"):
        repo.create(product)
    execute.side_effect = IntegrityError("DELETE", {}, ReferencedProduct())
    with pytest.raises(ProductConflict, match="change history"):
        repo.delete(7)


def test_alembic_emits_catalog_schema_without_connecting():
    output = StringIO()
    command.upgrade(Config("alembic.ini", output_buffer=output), "head", sql=True)
    ddl = output.getvalue()

    assert "CREATE EXTENSION IF NOT EXISTS vector;" in ddl
    assert "embedding     vector(384)," in ddl
    assert "REFERENCES products(product_id)" in ddl
    assert "WHEN (OLD.price IS DISTINCT FROM NEW.price OR OLD.stock IS DISTINCT FROM NEW.stock)" in ddl
    assert "INSERT INTO product_changes (product_id) VALUES (NEW.product_id)" in ddl
    assert "USING hnsw (embedding vector_cosine_ops)" in ddl
    assert "WHERE processed_at IS NULL" in ddl
