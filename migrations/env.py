from alembic import context

from app.db import database_url, open_engine


def run_migrations() -> None:
    if context.is_offline_mode():
        context.configure(dialect_name="postgresql")
        with context.begin_transaction():
            context.run_migrations()
        return

    url = database_url()
    if url is None:
        raise SystemExit("Set DATABASE_URL to run PostgreSQL migrations.")
    engine = open_engine(url)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


run_migrations()
