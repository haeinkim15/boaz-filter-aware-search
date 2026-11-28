"""Load a validated product Parquet and embedding bundle into Qdrant."""

import argparse
from contextlib import closing
from pathlib import Path

from qdrant_client import models
from qdrant_client.http.exceptions import ApiException

from app.schemas import EMBEDDING_DIMENSION
from scripts.generate_embeddings import DEFAULT_INPUT
from scripts.search_qdrant import DEFAULT_COLLECTION, open_qdrant
from scripts.seed_products import load_bundle


PAYLOAD_INDEXES = {
    "price": models.PayloadSchemaType.INTEGER,
    "stock": models.PayloadSchemaType.INTEGER,
    "category": models.PayloadSchemaType.KEYWORD,
}
BATCH_SIZE = 256


def seed_collection(client, collection, rows):
    vectors = models.VectorParams(size=EMBEDDING_DIMENSION, distance=models.Distance.COSINE)
    if not client.collection_exists(collection):
        client.create_collection(collection, vectors_config=vectors)
    info = client.get_collection(collection)
    current = info.config.params.vectors
    if not isinstance(current, models.VectorParams) or (
        current.size, current.distance
    ) != (vectors.size, vectors.distance):
        raise ValueError(f"Collection {collection!r} requires a single 384-dimensional cosine vector.")
    for field, schema in PAYLOAD_INDEXES.items():
        existing = info.payload_schema.get(field)
        if existing is not None and existing.data_type != schema:
            raise ValueError(f"Collection {collection!r} has an incompatible index for {field!r}.")

    expected_ids = {row["product_id"] for row in rows}
    offset = None
    while True:
        points, offset = client.scroll(collection, offset=offset, limit=1000, with_payload=False)
        if any(point.id not in expected_ids for point in points):
            raise ValueError(f"Collection {collection!r} contains other product IDs. Use a separate collection.")
        if offset is None:
            break

    for field, schema in PAYLOAD_INDEXES.items():
        if field not in info.payload_schema:
            result = client.create_payload_index(collection, field, schema, wait=True)
            if result.status != models.UpdateStatus.COMPLETED:
                raise RuntimeError(f"Index creation for {field!r} did not complete: {result.status.value}.")
    for offset in range(0, len(rows), BATCH_SIZE):
        points = [models.PointStruct(
            id=row["product_id"], vector=row["embedding"].tolist(),
            payload={field: row[field] for field in PAYLOAD_INDEXES},
        ) for row in rows[offset : offset + BATCH_SIZE]]
        result = client.upsert(collection, points, wait=True)
        if result.status != models.UpdateStatus.COMPLETED:
            raise RuntimeError(f"Upsert at row offset {offset} did not complete: {result.status.value}.")
    if client.count(collection, exact=True).count != len(rows):
        raise RuntimeError(f"Point count in {collection!r} does not match the input bundle.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("parquet", type=Path, nargs="?", default=DEFAULT_INPUT)
    parser.add_argument("--bundle", type=Path, help="Defaults to <parquet stem>_embeddings beside the Parquet file.")
    parser.add_argument("--collection", default=DEFAULT_COLLECTION)
    args = parser.parse_args()
    bundle = args.bundle or args.parquet.with_name(f"{args.parquet.stem}_embeddings")

    try:
        rows = load_bundle(args.parquet, bundle)
        with closing(open_qdrant()) as client:
            seed_collection(client, args.collection, rows)
    except (OSError, ValueError, RuntimeError, ApiException) as error:
        parser.exit(1, f"Qdrant load failed: {error}\n")
    print(f"Loaded {len(rows):,} products into {args.collection}.")


if __name__ == "__main__":
    main()
