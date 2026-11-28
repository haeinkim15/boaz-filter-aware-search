"""Shared process-local text encoder for the CLI and API."""
import os
import sys
from functools import lru_cache
from pathlib import Path
from time import perf_counter

if __package__:
    from .generate_embeddings import MODEL_NAME, MODEL_REVISION
else:
    from generate_embeddings import MODEL_NAME, MODEL_REVISION


class TextEncoder:
    """Keep the model and a bounded query-vector cache for this process."""

    def __init__(self, threads=2):
        start = perf_counter()
        import torch
        from sentence_transformers import SentenceTransformer
        torch.set_num_threads(threads)
        cache = Path(os.environ.get("HF_HUB_CACHE", Path(sys.prefix) / "hf"))
        snapshot = cache / ("models--" + MODEL_NAME.replace("/", "--")) / "snapshots" / MODEL_REVISION
        required = ["modules.json", "config.json", "model.safetensors", "tokenizer.json", "1_Pooling/config.json"]
        cached = all((snapshot / name).is_file() for name in required)
        # A complete pinned local snapshot needs no Hub metadata requests.
        self.model = SentenceTransformer(
            str(snapshot) if cached else MODEL_NAME,
            **({} if cached else {"revision": MODEL_REVISION}),
            model_kwargs={"use_safetensors": True}, device="cpu",
        )
        self.load_ms = (perf_counter() - start) * 1000

    @lru_cache(maxsize=128)
    def _encode(self, text):
        return self.model.encode(text, normalize_embeddings=True, precision="float32",
                                 show_progress_bar=False)

    def encode(self, text):
        text = text.strip()
        if not text:
            raise ValueError("검색어를 입력하세요.")
        return self._encode(text)

