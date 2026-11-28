"""Validate and load the matching product Parquet and embedding bundle into PostgreSQL."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
from sqlalchemy import insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.db import database_url, open_engine
from app.products import products
from app.schemas import EMBEDDING_DIMENSION, ProductFields, is_normalized
from scripts.generate_embeddings import DEFAULT_INPUT, MODEL_NAME, MODEL_REVISION, TEXT_TEMPLATE

BATCH_SIZE = 1_000


def load_bundle(parquet: Path, bundle: Path) -> list[dict]:
    metadata_path = bundle / "embedding_metadata.json"
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise FileNotFoundError(
            f"Embedding metadata is missing at {metadata_path}. In PowerShell, generate the bundle with "
            f"`.\\.venv-data\\Scripts\\python.exe scripts\\generate_embeddings.py \"{parquet}\"`; "
            "see the data regeneration instructions in README.md."
        ) from error

    with parquet.open("rb") as source:
        source_hash = hashlib.file_digest(source, "sha256").hexdigest()
        if not isinstance(metadata, dict) or metadata.get("source_sha256") != source_hash:
            raise ValueError("The Parquet SHA-256 does not match the embedding metadata.")
        source.seek(0)
        table = pq.read_table(source, columns=[*ProductFields.model_fields, "category"])

    if table.num_rows == 0:
        raise ValueError("The input Parquet file is empty.")
    expected_metadata = {
        "row_count": table.num_rows,
        "model_name": MODEL_NAME,
        "model_revision": MODEL_REVISION,
        "dimension": EMBEDDING_DIMENSION,
        "dtype": "float32",
        "normalized": True,
        "similarity": "cosine",
        "text_template": TEXT_TEMPLATE,
    }
    for key, expected in expected_metadata.items():
        if metadata.get(key) != expected:
            raise ValueError(f"Unexpected embedding metadata value for {key}.")

    ids = np.load(bundle / "product_ids.npy", allow_pickle=False)
    expected_ids = table["product_id"].to_numpy()
    if (
        not isinstance(ids, np.ndarray)
        or ids.dtype != np.int64
        or ids.shape != (table.num_rows,)
        or not np.issubdtype(expected_ids.dtype, np.signedinteger)
        or not np.array_equal(ids, expected_ids)
        or np.unique(ids).size != ids.size
    ):
        raise ValueError("Embedding product IDs must be unique int64 values in Parquet row order.")

    vectors = np.load(bundle / "embeddings.npy", allow_pickle=False)
    if (
        not isinstance(vectors, np.ndarray)
        or vectors.shape != (table.num_rows, EMBEDDING_DIMENSION)
        or not np.issubdtype(vectors.dtype, np.float32)
        or not is_normalized(vectors)
    ):
        raise ValueError("Embeddings must be finite, L2-normalized float32 vectors of length 384.")

    rows = []
    for row, vector in zip(table.to_pylist(), vectors, strict=True):
        category = row.pop("category")
        values = ProductFields.model_validate(row).insert_values()
        if values["category"] != category:
            raise ValueError(f"Category does not match category_path for product {values['product_id']}.")
        rows.append({**values, "embedding": vector})
    return rows


def insert_bundle(engine: Engine, rows: list[dict]) -> None:
    with engine.begin() as connection:
        for offset in range(0, len(rows), BATCH_SIZE):
            connection.execute(insert(products), rows[offset : offset + BATCH_SIZE])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("parquet", type=Path, nargs="?", default=DEFAULT_INPUT)
    parser.add_argument("--bundle", type=Path, help="Defaults to <parquet stem>_embeddings beside the Parquet file.")
    args = parser.parse_args()
    bundle = args.bundle or args.parquet.with_name(f"{args.parquet.stem}_embeddings")

    try:
        url = database_url()
        if url is None:
            raise ValueError("Set DATABASE_URL to connect to PostgreSQL.")
        rows = load_bundle(args.parquet, bundle)
        engine = open_engine(url)
        try:
            insert_bundle(engine, rows)
        finally:
            engine.dispose()
    except (OSError, ValueError) as error:
        parser.exit(1, f"Product load failed: {error}\n")
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) == "23505":
            parser.exit(1, "Product load failed: duplicate product ID or parent ASIN. No rows were committed.\n")
        parser.exit(1, "Product load failed: PostgreSQL rejected the data. No rows were committed.\n")
    except SQLAlchemyError:
        parser.exit(1, "Product load failed: check the PostgreSQL connection and Alembic revision.\n")
    print(f"Loaded {len(rows):,} products.")


if __name__ == "__main__":
    main()
