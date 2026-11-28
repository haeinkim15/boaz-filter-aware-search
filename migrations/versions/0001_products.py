"""Create the product catalog and its price and stock change log."""

from alembic import op

revision = "0001_products"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("""
        CREATE TABLE products (
          product_id    int         PRIMARY KEY CHECK (product_id > 0),
          parent_asin   text        NOT NULL UNIQUE CHECK (btrim(parent_asin) <> ''),
          name          text        NOT NULL CHECK (btrim(name) <> ''),
          description   text        NOT NULL CHECK (btrim(description) <> ''),
          price         int         NOT NULL CHECK (price > 0),
          stock         int         NOT NULL CHECK (stock >= 0),
          category      text        NOT NULL CHECK (btrim(category) <> ''),
          category_path text[]      NOT NULL CHECK (cardinality(category_path) > 0),
          embedding     vector(384),
          updated_at    timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE TABLE product_changes (
          change_id    bigserial   PRIMARY KEY,
          product_id   int         NOT NULL REFERENCES products(product_id),
          changed_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
          processed_at timestamptz
        )
    """)
    op.execute("""
        CREATE FUNCTION on_product_update() RETURNS trigger AS $$
        BEGIN
          NEW.updated_at := clock_timestamp();
          INSERT INTO product_changes (product_id) VALUES (NEW.product_id);
          RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""
        CREATE TRIGGER products_on_update
        BEFORE UPDATE ON products
        FOR EACH ROW
        WHEN (OLD.price IS DISTINCT FROM NEW.price OR OLD.stock IS DISTINCT FROM NEW.stock)
        EXECUTE FUNCTION on_product_update()
    """)
    op.execute("CREATE INDEX products_category_idx ON products (category)")
    op.execute("CREATE INDEX products_price_idx ON products (price)")
    op.execute("CREATE INDEX products_stock_idx ON products (stock)")
    op.execute("""
        CREATE INDEX products_embedding_idx ON products
        USING hnsw (embedding vector_cosine_ops)
        WITH (m = 16, ef_construction = 64)
    """)
    op.execute("""
        CREATE INDEX product_changes_pending_idx ON product_changes (change_id)
        WHERE processed_at IS NULL
    """)


def downgrade() -> None:
    op.drop_table("product_changes")
    op.drop_table("products")
    op.execute("DROP FUNCTION on_product_update()")
