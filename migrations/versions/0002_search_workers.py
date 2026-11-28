"""Add durable embedding and Qdrant work queues with transactional enqueueing."""

from alembic import op

revision = "0002_search_workers"
down_revision = "0001_products"
branch_labels = None
depends_on = None


def upgrade() -> None:
    common = """
        status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','running','done','failed')),
        attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
        run_after timestamptz NOT NULL DEFAULT clock_timestamp(),
        locked_until timestamptz,
        lock_token text,
        last_error text,
        updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
    """
    op.execute(f"""CREATE TABLE embedding_jobs (
        product_id integer PRIMARY KEY REFERENCES products(product_id) ON DELETE CASCADE,
        model_revision text NOT NULL DEFAULT 'e8f8c211226b894fcb81acc59f3b34ba3efd5f42',
        {common}
    )""")
    op.execute("CREATE SEQUENCE qdrant_sync_revision_seq")
    # No FK: a deletion must remain deliverable after its product disappears.
    op.execute(f"""CREATE TABLE qdrant_sync_jobs (
        product_id integer PRIMARY KEY,
        revision bigint NOT NULL DEFAULT nextval('qdrant_sync_revision_seq'),
        operation text NOT NULL CHECK (operation IN ('upsert','payload','delete')),
        {common}
    )""")
    for table in ("embedding_jobs", "qdrant_sync_jobs"):
        op.execute(f"CREATE INDEX {table}_due_idx ON {table} (run_after, product_id) "
                   "WHERE status IN ('pending','running')")

    op.execute("""
        CREATE FUNCTION enqueue_qdrant_product(pid integer, requested_operation text)
        RETURNS void LANGUAGE sql AS $$
          INSERT INTO qdrant_sync_jobs (product_id, operation)
          VALUES (pid, requested_operation)
          ON CONFLICT (product_id) DO UPDATE SET
            revision = nextval('qdrant_sync_revision_seq'),
            operation = CASE
              WHEN EXCLUDED.operation = 'payload'
                   AND qdrant_sync_jobs.operation = 'upsert'
                   AND qdrant_sync_jobs.status <> 'done' THEN 'upsert'
              ELSE EXCLUDED.operation END,
            status = 'pending', attempts = 0, run_after = clock_timestamp(),
            locked_until = NULL, lock_token = NULL, last_error = NULL,
            updated_at = clock_timestamp();
        $$
    """)
    op.execute("""
        CREATE FUNCTION enqueue_product_search_work() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            PERFORM enqueue_qdrant_product(OLD.product_id, 'delete');
            RETURN OLD;
          END IF;

          IF TG_OP = 'INSERT' OR OLD.embedding IS DISTINCT FROM NEW.embedding THEN
            IF NEW.embedding IS NULL THEN
              INSERT INTO embedding_jobs (product_id) VALUES (NEW.product_id)
              ON CONFLICT (product_id) DO UPDATE SET
                status = 'pending', attempts = 0, run_after = clock_timestamp(),
                locked_until = NULL, lock_token = NULL, last_error = NULL,
                updated_at = clock_timestamp();
              IF TG_OP = 'UPDATE' THEN
                PERFORM enqueue_qdrant_product(NEW.product_id, 'delete');
              END IF;
            ELSE
              UPDATE embedding_jobs SET status = 'done', locked_until = NULL,
                lock_token = NULL, last_error = NULL, updated_at = clock_timestamp()
              WHERE product_id = NEW.product_id;
              PERFORM enqueue_qdrant_product(NEW.product_id, 'upsert');
            END IF;
          ELSIF NEW.embedding IS NOT NULL AND (
            OLD.price IS DISTINCT FROM NEW.price OR OLD.stock IS DISTINCT FROM NEW.stock
            OR OLD.category IS DISTINCT FROM NEW.category
          ) THEN
            PERFORM enqueue_qdrant_product(NEW.product_id, 'payload');
          END IF;
          RETURN NEW;
        END;
        $$
    """)
    op.execute("""CREATE TRIGGER products_queue_search_work
        AFTER INSERT OR UPDATE OR DELETE ON products
        FOR EACH ROW EXECUTE FUNCTION enqueue_product_search_work()""")
    # Upgrade existing catalogs too. These writes never change the product vectors.
    op.execute("INSERT INTO embedding_jobs (product_id) SELECT product_id FROM products WHERE embedding IS NULL")
    op.execute("""INSERT INTO qdrant_sync_jobs (product_id, operation)
        SELECT product_id, 'upsert' FROM products WHERE embedding IS NOT NULL""")


def downgrade() -> None:
    op.execute("DROP TRIGGER products_queue_search_work ON products")
    op.execute("DROP FUNCTION enqueue_product_search_work()")
    op.execute("DROP FUNCTION enqueue_qdrant_product(integer, text)")
    op.drop_table("embedding_jobs")
    op.drop_table("qdrant_sync_jobs")
    op.execute("DROP SEQUENCE qdrant_sync_revision_seq")
