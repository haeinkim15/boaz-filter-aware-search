"""Encode the fixed shared benchmark queries with the product embedding model."""
import argparse
import hashlib
import json
from pathlib import Path
import numpy as np
if __package__:
    from .generate_embeddings import MODEL_NAME, MODEL_REVISION
else:
    from generate_embeddings import MODEL_NAME, MODEL_REVISION

QUERIES = [
    "lightweight camping chair", "waterproof two person camping tent",
    "warm sleeping bag for hiking", "portable camping stove",
    "cycling helmet for adults", "fishing rod for beginners",
    "golf gloves", "swimming goggles",
    "가벼운 캠핑 의자", "방수 등산 배낭", "축구공", "요가 매트",
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("data/queries"))
    args = parser.parse_args()
    if args.output_dir.exists():
        raise ValueError("Output already exists; choose a new directory")
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(MODEL_NAME, revision=MODEL_REVISION,
                                model_kwargs={"use_safetensors": True}, device="cpu")
    vectors = model.encode(QUERIES, normalize_embeddings=True, convert_to_numpy=True,
                           precision="float32", show_progress_bar=True)
    if vectors.shape != (len(QUERIES), 384) or not np.isfinite(vectors).all():
        raise ValueError("Invalid query vectors")
    args.output_dir.mkdir(parents=True)
    path = args.output_dir / "query_vectors.npy"
    np.save(path, vectors, allow_pickle=False)
    manifest = {"model_name": MODEL_NAME, "model_revision": MODEL_REVISION,
                "queries": QUERIES, "max_sequence_length": model.max_seq_length,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "note": "Fixed exploratory query set; reuse the same vectors for B and C"}
    (args.output_dir / "queries.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

