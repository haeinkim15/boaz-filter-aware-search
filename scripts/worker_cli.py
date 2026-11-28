"""Shared command-line lifecycle for the two separately deployed workers."""

import argparse
from contextlib import ExitStack
import json
import os
import signal
from threading import Event

from sqlalchemy.exc import SQLAlchemyError

from app.db import database_url, open_engine
from app.embedding_worker import EmbeddingWorker
from app.jobs import WorkError
from app.qdrant_sync import QdrantSyncWorker
from scripts.query_encoder import TextEncoder
from scripts.search_qdrant import DEFAULT_COLLECTION, open_qdrant


def main(kind):
    parser = argparse.ArgumentParser(description=f"Run the durable {kind} worker separately from the API")
    parser.add_argument("--once", action="store_true", help="Process at most one batch, then exit")
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--poll-interval", type=float, default=1)
    parser.add_argument("--lease-seconds", type=float, default=300)
    parser.add_argument("--max-attempts", type=int, default=5)
    parser.add_argument("--retry-seconds", type=float, default=1)
    parser.add_argument("--retry-failed", action="store_true", help="Reset failed jobs before processing")
    if kind == "embedding":
        parser.add_argument("--threads", type=int, default=2)
    else:
        parser.add_argument("--collection", default=os.environ.get("QDRANT_COLLECTION") or DEFAULT_COLLECTION)
    args = parser.parse_args()
    if min(args.batch_size, args.poll_interval, args.lease_seconds, args.max_attempts, args.retry_seconds) <= 0:
        parser.error("Batch size, intervals, lease and attempt limit must be positive")
    if kind == "embedding" and args.threads < 1:
        parser.error("--threads must be positive")
    stop = Event()
    for name in ("SIGINT", "SIGTERM"):
        signal.signal(getattr(signal, name), lambda *_: stop.set())
    try:
        url = database_url()
        if url is None:
            parser.error("Set DATABASE_URL before starting the worker")
        with ExitStack() as stack:
            engine = open_engine(url)
            stack.callback(engine.dispose)
            options = dict(lease_seconds=args.lease_seconds, max_attempts=args.max_attempts,
                           retry_seconds=args.retry_seconds)
            if kind == "embedding":
                worker = EmbeddingWorker(engine, encoder_factory=lambda: TextEncoder(args.threads), **options)
            else:
                client = open_qdrant()
                stack.callback(client.close)
                worker = QdrantSyncWorker(engine, client, args.collection, **options)
                stack.enter_context(worker.locked())
            if args.retry_failed:
                print(json.dumps({"worker": kind, "reset_failed": worker.queue.retry_failed()}), flush=True)
            failed = False
            while not stop.is_set():
                processed = 0
                for _ in range(args.batch_size):
                    if stop.is_set():
                        break
                    result = worker.run_once()
                    if result is None:
                        break
                    processed += 1
                    failed |= result["status"] in {"retry", "failed"}
                    print(json.dumps({"worker": kind, **result}), flush=True)
                if args.once:
                    return 1 if failed else 0
                if processed == 0:
                    stop.wait(args.poll_interval)
    except (OSError, ValueError, SQLAlchemyError, WorkError) as error:
        parser.exit(1, f"{kind} worker stopped: {type(error).__name__}. Check migrations and worker settings.\n")
    return 0
