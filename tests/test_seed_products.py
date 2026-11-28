import hashlib
import json

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from scripts.generate_embeddings import DIMENSION, MODEL_NAME, MODEL_REVISION, TEXT_TEMPLATE, write_embeddings
from scripts.preprocess import PRODUCT_SCHEMA
from scripts.seed_products import load_bundle


@pytest.fixture
def bundle_paths(tmp_path):
    parquet = tmp_path / "products.parquet"
    bundle = tmp_path / "products_embeddings"
    rows = [
        {"product_id": product_id, "parent_asin": f"ASIN-{product_id}", "name": "Tent", "description": "Demo",
         "price": 4999, "category": "Tents", "stock": 0, "category_path": ["Sports & Outdoors", "Camping", "Tents"]}
        for product_id in [3, 17]
    ]
    pq.write_table(pa.Table.from_pylist(rows, schema=PRODUCT_SCHEMA), parquet)
    vectors = np.zeros((2, DIMENSION), dtype=np.float32)
    vectors[0, 0] = vectors[1, 1] = 1
    write_embeddings(bundle, vectors, np.array([3, 17], dtype=np.int64), {
        "source_sha256": hashlib.sha256(parquet.read_bytes()).hexdigest(),
        "row_count": 2,
        "dimension": DIMENSION,
        "dtype": "float32",
        "model_name": MODEL_NAME,
        "model_revision": MODEL_REVISION,
        "text_template": TEXT_TEMPLATE,
        "normalized": True,
        "similarity": "cosine",
    })
    return parquet, bundle


def test_load_preserves_sparse_ids_price_and_vector_alignment(bundle_paths):
    rows = load_bundle(*bundle_paths)

    assert [row["product_id"] for row in rows] == [3, 17]
    assert [row["price"] for row in rows] == [4999, 4999]
    assert [row["embedding"].argmax() for row in rows] == [0, 1]


def test_rejects_mismatched_file_hash(bundle_paths):
    parquet, bundle = bundle_paths
    metadata = bundle / "embedding_metadata.json"
    values = json.loads(metadata.read_text(encoding="utf-8"))
    metadata.write_text(json.dumps({**values, "source_sha256": "0" * 64}), encoding="utf-8")

    with pytest.raises(ValueError, match="SHA-256"):
        load_bundle(parquet, bundle)


def test_missing_metadata_explains_how_to_generate_bundle(bundle_paths):
    parquet, bundle = bundle_paths
    (bundle / "embedding_metadata.json").unlink()

    with pytest.raises(FileNotFoundError, match="generate_embeddings.py"):
        load_bundle(parquet, bundle)


def test_rejects_out_of_order_vector_ids(bundle_paths):
    parquet, bundle = bundle_paths
    np.save(bundle / "product_ids.npy", np.array([17, 3], dtype=np.int64), allow_pickle=False)

    with pytest.raises(ValueError, match="Parquet row order"):
        load_bundle(parquet, bundle)


@pytest.mark.parametrize("shape,dtype", [((2, DIMENSION - 1), np.float32), ((2, DIMENSION), np.float64),
                                          ((2, DIMENSION), np.float32)])
def test_rejects_invalid_vectors(bundle_paths, shape, dtype):
    parquet, bundle = bundle_paths
    np.save(bundle / "embeddings.npy", np.zeros(shape, dtype=dtype), allow_pickle=False)

    with pytest.raises(ValueError, match="L2-normalized float32"):
        load_bundle(parquet, bundle)
