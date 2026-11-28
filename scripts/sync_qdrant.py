"""Run PostgreSQL-to-Qdrant delivery from the durable synchronization queue."""

from scripts.worker_cli import main

if __name__ == "__main__":
    raise SystemExit(main("qdrant"))
