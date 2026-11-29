"""Read A's unchanged bundle and compute a DB-independent cosine reference."""
import hashlib
import json
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

from scripts.generate_embeddings import MODEL_NAME, MODEL_REVISION
from scripts.search_pgvector import SearchFilters


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")


class BenchmarkData:
    def __init__(self, path, bundle=None):
        path = Path(path)
        bundle = Path(bundle) if bundle else path.with_name(path.stem+"_embeddings")
        self.metadata = read_json(bundle/"embedding_metadata.json")
        self.hashes = {"parquet": digest(path), "embeddings": digest(bundle/"embeddings.npy"),
                       "product_ids": digest(bundle/"product_ids.npy")}
        require(self.hashes["parquet"] == self.metadata["source_sha256"], "Parquet checksum mismatch")
        require((self.metadata["model_name"], self.metadata["model_revision"]) == (MODEL_NAME, MODEL_REVISION), "Product model mismatch")
        table = pq.read_table(path, columns=["product_id", "price", "stock", "category"])
        self.ids = table["product_id"].to_numpy().astype(np.int64)
        self.price = table["price"].to_numpy()
        self.stock = table["stock"].to_numpy()
        self.category = np.asarray(table["category"].to_pylist())
        self.vectors = np.load(bundle/"embeddings.npy", allow_pickle=False)
        mapped = np.load(bundle/"product_ids.npy", allow_pickle=False)
        n = len(self.ids)
        require(n > 0 and n == self.metadata["row_count"], "Invalid row count")
        require(len(set(self.ids)) == n and (self.ids > 0).all(), "Invalid product IDs")
        require(np.array_equal(self.ids, mapped), "ID order mismatch")
        require(self.vectors.shape == (n, 384) and self.vectors.dtype == np.float32, "Invalid product vectors")
        require(np.isfinite(self.vectors).all() and np.allclose(np.linalg.norm(self.vectors, axis=1), 1, atol=1e-5), "Product vectors must be normalized")
        require(self.price.dtype.kind in "iu" and (self.price > 0).all(), "Invalid price")
        require(self.stock.dtype.kind in "iu" and (self.stock >= 0).all(), "Invalid stock")
        require(all(isinstance(c, str) and c.strip() for c in self.category), "Invalid category")
        self.index = {int(pid): i for i, pid in enumerate(self.ids)}

    def mask(self, filters):
        SearchFilters(**filters).validate()
        mask = np.ones(len(self.ids), dtype=bool)
        if filters.get("min_price") is not None:
            mask &= self.price >= filters["min_price"]
        if filters.get("max_price") is not None:
            mask &= self.price <= filters["max_price"]
        if filters.get("in_stock") is not None:
            mask &= (self.stock > 0) == filters["in_stock"]
        if filters.get("category") is not None:
            mask &= self.category == filters["category"]
        return mask

    def exact(self, vector, filters, k=10):
        rows = np.flatnonzero(self.mask(filters))
        if not len(rows):
            return {"ids": [], "scores": []}
        v = self.vectors[rows].astype(np.float64)
        q = np.asarray(vector, dtype=np.float64)
        scores = (v @ q) / (np.linalg.norm(v, axis=1) * np.linalg.norm(q))
        order = np.lexsort((self.ids[rows], -scores))[:k]
        return {"ids": self.ids[rows[order]].tolist(), "scores": scores[order].tolist()}


def load_queries(directory):
    directory = Path(directory)
    manifest = read_json(directory/"queries.json")
    require((manifest["model_name"], manifest["model_revision"]) == (MODEL_NAME, MODEL_REVISION), "Query model mismatch")
    require(digest(directory/"query_vectors.npy") == manifest["sha256"], "Query checksum mismatch")
    vectors = np.load(directory/"query_vectors.npy", allow_pickle=False)
    require(bool(manifest["queries"]), "No queries")
    require(vectors.dtype == np.float32 and vectors.shape == (len(manifest["queries"]), 384), "Query shape mismatch")
    require(np.isfinite(vectors).all() and np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-5), "Invalid query vectors")
    return manifest, vectors


def load_workload(directory):
    directory = Path(directory)
    manifest = read_json(directory/"manifest.json")
    for name, expected in manifest["files"].items():
        require(digest(directory/name) == expected, f"Workload changed: {name}")
    return manifest, read_json(directory/"cases.json"), read_json(directory/"truth.json"), np.load(directory/"query_vectors.npy", allow_pickle=False)
