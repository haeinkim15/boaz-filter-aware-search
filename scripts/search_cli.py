"""Run B search using an existing query vector or text encoded by the shared model."""
import argparse
import json
import os
import sys
from pathlib import Path
from time import perf_counter
import numpy as np
import psycopg
if __package__:
    from .query_encoder import TextEncoder
    from .search_pgvector import PgvectorSearch, SearchFilters
else:
    from query_encoder import TextEncoder
    from search_pgvector import PgvectorSearch, SearchFilters



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--text")
    source.add_argument("--vector-file", type=Path)
    source.add_argument("--interactive", action="store_true", help="Load once and search repeatedly; /quit exits")
    parser.add_argument("--timings", action="store_true", help="Print startup and per-query timings to stderr")
    parser.add_argument("--threads", type=int, default=2, help="Text encoder CPU threads (default: 2)")
    parser.add_argument("--query-index", type=int, default=0)
    parser.add_argument("--max-price", type=int)
    parser.add_argument("--min-price", type=int)
    parser.add_argument("--in-stock", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--category")
    parser.add_argument("--mode", choices=["exact", "ann"], default="exact")
    parser.add_argument("--ef-search", type=int, default=100)
    parser.add_argument("--iterative-scan", choices=["off", "strict_order", "relaxed_order"], default="strict_order")
    parser.add_argument("--explain", action="store_true")
    args = parser.parse_args()
    if args.threads < 1:
        parser.error("--threads must be positive")
    if args.text is not None and not args.text.strip():
        parser.error("--text cannot be blank")
    if not os.environ.get("DATABASE_URL"):
        parser.error("Set DATABASE_URL first")
    filters = SearchFilters(args.max_price, args.in_stock, args.category, args.min_price)
    filters.sql()
    startup = perf_counter()
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True, connect_timeout=10) as conn:
        client = PgvectorSearch(conn)
        db_init_ms = (perf_counter() - startup) * 1000
        encoder = TextEncoder(args.threads) if args.text is not None or args.interactive else None
        if args.timings:
            print(json.dumps({"db_init_ms": round(db_init_ms, 2),
                              "model_load_ms": round(encoder.load_ms, 2) if encoder else 0}), file=sys.stderr)
        method = client.explain if args.explain else client.search

        def run(text=None, vector=None):
            start = perf_counter()
            if text is not None:
                vector = encoder.encode(text)
            encoded = perf_counter()
            result = method(vector, filters, mode=args.mode, ef_search=args.ef_search,
                            iterative_scan=args.iterative_scan)
            finished = perf_counter()
            print(json.dumps(result, indent=2, ensure_ascii=False))
            if args.timings:
                print(json.dumps({"encode_ms": round((encoded - start) * 1000, 2),
                                  "search_ms": round((finished - encoded) * 1000, 2),
                                  "query_total_ms": round((finished - start) * 1000, 2)}), file=sys.stderr)

        if args.interactive:
            print("모델 준비 완료. 검색어를 입력하세요. 종료: /quit 또는 Ctrl+C", file=sys.stderr)
            while True:
                try:
                    text = input("검색어> " if sys.stdin.isatty() else "")
                except (EOFError, KeyboardInterrupt):
                    break
                if text.strip() == "/quit":
                    break
                if not text.strip():
                    continue
                run(text=text)
        elif args.text is not None:
            run(text=args.text)
        else:
            vectors = np.load(args.vector_file, allow_pickle=False)
            run(vector=vectors if vectors.ndim == 1 else vectors[args.query_index])


if __name__ == "__main__":
    main()

