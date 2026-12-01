import json

import pytest
from fastapi.testclient import TestClient

from app.main import app


def write_run(root, name="sample_test", status="completed"):
    folder = root / name
    folder.mkdir()
    info = {"status": status, "started_at_utc": "2026-12-01T00:00:00+00:00", "finished_at_utc": "2026-12-01T00:01:00+00:00",
            "snapshot": {"verified": True, "postgres_count": 1000}, "repeats": 5, "warmup": 1, "source_revision": "abc123"}
    metrics = [{"engine": engine, "mode": "ann", "target_selectivity": .1, "actual_selectivity": .102,
                "eligible_count": 102, "requests": 60, "successes": 60, "error_rate": 0,
                "search_p95_ms": 12.5, "search_p50_ms": 10, "recall_at_10": .95} for engine in ("pgvector", "qdrant")]
    (folder / "run.json").write_text(json.dumps(info), encoding="utf-8")
    (folder / "summary.json").write_text(json.dumps(metrics), encoding="utf-8")
    return folder


def test_completed_results_and_metadata(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DASHBOARD_BENCHMARK_DIR", str(tmp_path))
    write_run(tmp_path)
    write_run(tmp_path, "running_test", "running")
    with TestClient(app) as client:
        items = client.get("/api/benchmarks").json()["items"]
        assert [item["id"] for item in items] == ["sample_test"]
        payload = client.get("/api/benchmarks/sample_test").json()
        assert payload["rows"] == 1000 and payload["metrics"][0]["search_p95_ms"] == 12.5
        assert "snapshot" not in payload
        assert client.get("/api/benchmarks/running_test").status_code == 404


def test_empty_and_invalid_results(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DASHBOARD_BENCHMARK_DIR", str(tmp_path))
    with TestClient(app) as client:
        assert client.get("/api/benchmarks").json() == {"items": []}
        folder = write_run(tmp_path)
        (folder / "summary.json").write_text('[{"engine": "unknown"}]')
        assert client.get("/api/benchmarks").json() == {"items": []}
        assert client.get("/api/benchmarks/sample_test").status_code == 404
        assert client.get("/api/benchmarks/..%5Csecret").status_code == 404


def test_unpaired_engines_are_not_exposed(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DASHBOARD_BENCHMARK_DIR", str(tmp_path))
    folder = write_run(tmp_path)
    metrics = json.loads((folder / "summary.json").read_text())
    (folder / "summary.json").write_text(json.dumps(metrics[:1]))
    with TestClient(app) as client:
        assert client.get("/api/benchmarks").json()["items"] == []
