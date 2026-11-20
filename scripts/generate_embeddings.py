"""Generate one normalized product embedding per row in a Parquet file."""

import argparse
import hashlib
import json
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq


PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = PROJECT_DIR / "data" / "sample" / "products_1000.parquet"
MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
MODEL_REVISION = "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"
DIMENSION = 384
TEXT_TEMPLATE = "{name}\n{description}"
INPUT_COLUMNS = ["product_id", "name", "description"]


def load_products(path):
    with path.open("rb") as source:
        source_hash = hashlib.file_digest(source, "sha256").hexdigest()
        source.seek(0)
        products = pq.read_table(source, columns=INPUT_COLUMNS)

    if not products.num_rows:
        raise ValueError("The input Parquet file is empty.")
    if any(column.null_count for column in products.columns):
        raise ValueError("product_id, name and description must not contain nulls.")
    if not pa.types.is_signed_integer(products["product_id"].type):
        raise ValueError("product_id must be a signed integer column.")
    if not all(
        pa.types.is_string(products[column].type) or pa.types.is_large_string(products[column].type)
        for column in ("name", "description")
    ):
        raise ValueError("name and description must be string columns.")

    ids = np.asarray(products["product_id"].to_numpy(), dtype=np.int64)
    if np.any(ids <= 0) or np.unique(ids).size != ids.size:
        raise ValueError("product_id values must be positive and unique.")

    texts = []
    names = products["name"].to_pylist()
    descriptions = products["description"].to_pylist()
    for product_id, name, description in zip(ids, names, descriptions, strict=True):
        name, description = name.strip(), description.strip()
        if not name or not description:
            raise ValueError(f"Blank name or description for product_id {product_id}.")
        texts.append(TEXT_TEMPLATE.format(name=name, description=description))
    return ids, texts, source_hash


def write_embeddings(output, embeddings, ids, metadata):
    # Publish all three files together so every bundle has a matching ID mapping.
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".embedding-", dir=output.parent) as temporary:
        staging = Path(temporary) / "bundle"
        staging.mkdir()
        np.save(staging / "embeddings.npy", embeddings, allow_pickle=False)
        np.save(staging / "product_ids.npy", ids, allow_pickle=False)
        (staging / "embedding_metadata.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        staging.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", type=Path, default=DEFAULT_INPUT, help="Input Parquet")
    parser.add_argument("--output-dir", type=Path, help="New directory for the output bundle")
    parser.add_argument("--batch-size", type=int, default=32, help="Encoding batch size (default: 32)")
    parser.add_argument("--device", help="Encoding device, such as cpu or cuda; auto-detected by default")
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error("--batch-size must be positive.")

    input_path = args.input.resolve()
    output = (args.output_dir or input_path.with_name(f"{input_path.stem}_embeddings")).resolve()
    if output.exists():
        raise FileExistsError(f"{output} already exists. Use --output-dir to save a new bundle.")

    ids, texts, source_hash = load_products(input_path)

    from sentence_transformers import SentenceTransformer

    print(f"Loading {MODEL_NAME} for {len(texts):,} products...", flush=True)
    model = SentenceTransformer(
        MODEL_NAME,
        revision=MODEL_REVISION,
        device=args.device,
        model_kwargs={"use_safetensors": True},
    )
    embeddings = model.encode(
        texts,
        batch_size=args.batch_size,
        convert_to_numpy=True,
        precision="float32",
        normalize_embeddings=True,
        show_progress_bar=True,
    )
    if embeddings.shape != (ids.size, DIMENSION) or embeddings.dtype != np.float32:
        raise ValueError(f"Unexpected embedding shape or dtype: {embeddings.shape}, {embeddings.dtype}")
    if not np.allclose(np.linalg.norm(embeddings, axis=1), 1.0, atol=1e-5):
        raise ValueError("Embeddings must be finite, normalized vectors.")

    metadata = {
        "model_name": MODEL_NAME,
        "model_revision": MODEL_REVISION,
        "sentence_transformers_version": version("sentence-transformers"),
        "max_sequence_length": model.max_seq_length,
        "row_count": ids.size,
        "dimension": DIMENSION,
        "dtype": str(embeddings.dtype),
        "normalized": True,
        "similarity": "cosine",
        "text_template": TEXT_TEMPLATE,
        "source_file": input_path.name,
        "source_sha256": source_hash,
        "embeddings_file": "embeddings.npy",
        "product_ids_file": "product_ids.npy",
        "row_mapping": "embeddings[i] corresponds to product_ids[i] and source Parquet row i",
    }
    write_embeddings(output, embeddings, ids, metadata)
    print(f"Saved {ids.size:,} embeddings ({DIMENSION} dimensions) to {output}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        raise SystemExit(f"Embedding generation failed: {error}") from error
