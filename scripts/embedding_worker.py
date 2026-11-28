"""Run product embedding generation from the PostgreSQL job queue."""

from scripts.worker_cli import main

if __name__ == "__main__":
    raise SystemExit(main("embedding"))
