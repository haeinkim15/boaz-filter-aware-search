import hashlib
import io
import json

import pytest

from scripts import setup_sample_data


def use_test_source_paths(monkeypatch, tmp_path):
    raw_dir = tmp_path / "raw"
    monkeypatch.setattr(setup_sample_data, "RAW_DIR", raw_dir)
    monkeypatch.setattr(setup_sample_data, "RAW_FILE", raw_dir / "full-00000-of-00008.parquet")
    return raw_dir


def test_downloads_source_to_final_path_only_after_hash_verification(monkeypatch, tmp_path):
    raw_dir = use_test_source_paths(monkeypatch, tmp_path)
    payload = b"pinned parquet test data"
    requested = []
    monkeypatch.setattr(setup_sample_data, "SOURCE_SHA256", hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(
        setup_sample_data,
        "urlopen",
        lambda url, timeout: requested.append((url, timeout)) or io.BytesIO(payload),
    )

    result = setup_sample_data.download_source()

    assert result.read_bytes() == payload
    assert requested == [(setup_sample_data.SOURCE_URL, 60)]
    assert list(raw_dir.glob(".download-*")) == []


def test_discards_download_when_source_hash_does_not_match(monkeypatch, tmp_path):
    raw_dir = use_test_source_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(setup_sample_data, "SOURCE_SHA256", "0" * 64)
    monkeypatch.setattr(setup_sample_data, "urlopen", lambda url, timeout: io.BytesIO(b"wrong source"))

    with pytest.raises(ValueError, match="SHA-256"):
        setup_sample_data.download_source()

    assert not setup_sample_data.RAW_FILE.exists()
    assert list(raw_dir.glob(".download-*")) == []


def test_does_not_overwrite_existing_source_with_wrong_hash(monkeypatch, tmp_path):
    use_test_source_paths(monkeypatch, tmp_path)
    setup_sample_data.RAW_FILE.parent.mkdir(parents=True)
    setup_sample_data.RAW_FILE.write_bytes(b"keep this file")
    monkeypatch.setattr(setup_sample_data, "urlopen", lambda url, timeout: pytest.fail("unexpected download"))

    with pytest.raises(ValueError, match="left unchanged"):
        setup_sample_data.download_source()

    assert setup_sample_data.RAW_FILE.read_bytes() == b"keep this file"


def test_refuses_additional_raw_parquet_shards(monkeypatch, tmp_path):
    raw_dir = use_test_source_paths(monkeypatch, tmp_path)
    raw_dir.mkdir()
    (raw_dir / "another.parquet").touch()
    monkeypatch.setattr(setup_sample_data, "urlopen", lambda url, timeout: pytest.fail("unexpected download"))

    with pytest.raises(ValueError, match="Only the pinned source shard"):
        setup_sample_data.download_source()


def test_validates_existing_bundle_against_sample_parquet(monkeypatch, tmp_path):
    sample = tmp_path / "products_1000.parquet"
    sample.write_bytes(b"sample parquet")
    bundle = tmp_path / "products_1000_embeddings"
    bundle.mkdir()
    for name in ("embeddings.npy", "product_ids.npy"):
        (bundle / name).write_bytes(b"data")
    metadata = {
        "source_sha256": hashlib.sha256(sample.read_bytes()).hexdigest(),
        "row_count": 1_000,
        "model_name": setup_sample_data.MODEL_NAME,
        "model_revision": setup_sample_data.MODEL_REVISION,
        "dimension": 384,
        "dtype": "float32",
        "normalized": True,
        "similarity": "cosine",
    }
    (bundle / "embedding_metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    monkeypatch.setattr(setup_sample_data, "SAMPLE_PARQUET", sample)
    monkeypatch.setattr(setup_sample_data, "SAMPLE_BUNDLE", bundle)

    setup_sample_data.validate_sample_bundle()

    metadata["source_sha256"] = "0" * 64
    (bundle / "embedding_metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    with pytest.raises(ValueError, match="source_sha256"):
        setup_sample_data.validate_sample_bundle()
