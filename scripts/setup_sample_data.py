"""Download and prepare the default sample dataset and embedding bundle."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import venv
from pathlib import Path
from urllib.request import urlopen


PROJECT_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
RAW_FILE = RAW_DIR / "full-00000-of-00008.parquet"
SOURCE_URL = (
    "https://huggingface.co/datasets/McAuley-Lab/Amazon-Reviews-2023/resolve/"
    "100524046db2ba65a5deb76ac87af7fdd8769f11/raw_meta_Sports_and_Outdoors/"
    "full-00000-of-00008.parquet"
)
SOURCE_SHA256 = "fbcc7e0b913413c2453097c849e55ef559cef23d2659b9b60e68521433f530fb"
SAMPLE_PARQUET = DATA_DIR / "sample" / "products_1000.parquet"
BENCHMARK_PARQUET = DATA_DIR / "processed" / "products_30000.parquet"
SAMPLE_BUNDLE = DATA_DIR / "sample" / "products_1000_embeddings"
MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
MODEL_REVISION = "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_source():
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    other_parquets = sorted(path for path in RAW_DIR.glob("*.parquet") if path != RAW_FILE)
    if other_parquets:
        names = ", ".join(path.name for path in other_parquets)
        raise ValueError(
            f"Only the pinned source shard is supported by this setup. "
            f"Remove or move other Parquet files from {RAW_DIR}: {names}"
        )

    if RAW_FILE.exists():
        actual_hash = sha256_file(RAW_FILE)
        if actual_hash != SOURCE_SHA256:
            raise ValueError(
                f"{RAW_FILE} already exists but its SHA-256 is {actual_hash}, "
                f"not the expected {SOURCE_SHA256}. It was left unchanged."
            )
        print(f"Verified existing source file: {RAW_FILE}")
        return RAW_FILE

    temporary_path = None
    digest = hashlib.sha256()
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".download-", suffix=".parquet", dir=RAW_DIR, delete=False
        ) as temporary:
            temporary_path = Path(temporary.name)
            print(f"Downloading pinned source shard from {SOURCE_URL}")
            with urlopen(SOURCE_URL, timeout=60) as response:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    temporary.write(chunk)
                    digest.update(chunk)

        actual_hash = digest.hexdigest()
        if actual_hash != SOURCE_SHA256:
            raise ValueError(
                f"Downloaded source SHA-256 is {actual_hash}, not the expected "
                f"{SOURCE_SHA256}. The incomplete file was discarded."
            )
        temporary_path.replace(RAW_FILE)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)

    print(f"Downloaded and verified source file: {RAW_FILE}")
    return RAW_FILE


def data_python_path():
    environment_dir = PROJECT_DIR / ".venv-data"
    if os.name == "nt":
        return environment_dir / "Scripts" / "python.exe"
    return environment_dir / "bin" / "python"


def ensure_data_environment():
    python = data_python_path()
    environment_dir = python.parents[1]
    if not python.exists():
        if environment_dir.exists():
            raise ValueError(
                f"{environment_dir} exists but has no Python executable at {python}. "
                "Move or repair this environment before rerunning setup."
            )
        print(f"Creating data environment: {environment_dir}")
        venv.EnvBuilder(with_pip=True).create(environment_dir)

    version = subprocess.run(
        [str(python), "-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"],
        cwd=PROJECT_DIR,
        capture_output=True,
        check=True,
        text=True,
    ).stdout.strip()
    if version not in {"3.11", "3.12"}:
        raise ValueError(f"{python} uses Python {version}; the data environment must use 3.11 or 3.12.")

    subprocess.run(
        [str(python), "-m", "pip", "install", "-r", str(PROJECT_DIR / "requirements.txt")],
        cwd=PROJECT_DIR,
        check=True,
    )
    return python


def prepare_parquets(python):
    outputs = (SAMPLE_PARQUET, BENCHMARK_PARQUET)
    existing = [path for path in outputs if path.exists()]
    if existing:
        if len(existing) != len(outputs) or any(
            not path.is_file() or path.stat().st_size == 0 for path in existing
        ):
            raise ValueError(
                "A partial or empty preprocessing output already exists. "
                "Existing files were left unchanged; inspect data/sample and data/processed before retrying."
            )
        print("Found both preprocessed Parquet files; skipping preprocessing.")
        return

    subprocess.run(
        [str(python), str(PROJECT_DIR / "scripts" / "preprocess.py")],
        cwd=PROJECT_DIR,
        check=True,
    )
    if any(not path.is_file() or path.stat().st_size == 0 for path in outputs):
        raise RuntimeError("Preprocessing completed without creating both expected Parquet files.")


def validate_sample_bundle():
    expected_files = (
        SAMPLE_BUNDLE / "embeddings.npy",
        SAMPLE_BUNDLE / "product_ids.npy",
        SAMPLE_BUNDLE / "embedding_metadata.json",
    )
    if any(not path.is_file() or path.stat().st_size == 0 for path in expected_files):
        raise ValueError(
            f"The existing embedding bundle at {SAMPLE_BUNDLE} is incomplete. "
            "It was left unchanged; inspect it before retrying."
        )

    metadata = json.loads(expected_files[2].read_text(encoding="utf-8"))
    expected_metadata = {
        "source_sha256": sha256_file(SAMPLE_PARQUET),
        "row_count": 1_000,
        "model_name": MODEL_NAME,
        "model_revision": MODEL_REVISION,
        "dimension": 384,
        "dtype": "float32",
        "normalized": True,
        "similarity": "cosine",
    }
    if not isinstance(metadata, dict):
        raise ValueError(f"Unexpected metadata in existing bundle at {expected_files[2]}.")
    for key, expected in expected_metadata.items():
        if metadata.get(key) != expected:
            raise ValueError(
                f"Existing embedding bundle metadata does not match the sample Parquet "
                f"({key}); bundle left unchanged."
            )


def prepare_embeddings(python):
    if SAMPLE_BUNDLE.exists():
        validate_sample_bundle()
        print("Found a matching sample embedding bundle; skipping embedding generation.")
        return

    environment = os.environ.copy()
    environment["HF_HUB_CACHE"] = str(PROJECT_DIR / ".venv-data" / "huggingface" / "hub")
    subprocess.run(
        [str(python), str(PROJECT_DIR / "scripts" / "generate_embeddings.py")],
        cwd=PROJECT_DIR,
        env=environment,
        check=True,
    )
    validate_sample_bundle()


def main():
    if sys.version_info[:2] not in {(3, 11), (3, 12)}:
        raise ValueError("Run setup with Python 3.11 or 3.12.")

    download_source()
    python = ensure_data_environment()
    prepare_parquets(python)
    prepare_embeddings(python)
    print("Sample data setup complete. Database migration and product seeding are not performed.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Sample data setup failed: {error}") from error
