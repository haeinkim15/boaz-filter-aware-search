"""Read completed team benchmark runs from a dedicated local directory."""
import json
import os
from pathlib import Path
import re
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ValidationError

router = APIRouter(prefix="/api/benchmarks", tags=["benchmarks"])
DEFAULT_ROOT = Path(__file__).resolve().parents[1] / "data" / "dashboard-benchmarks" / "runs"


class BenchmarkMetric(BaseModel):
    engine: Literal["pgvector", "qdrant"]
    mode: Literal["ann", "exact"]
    target_selectivity: float = Field(gt=0, le=1, allow_inf_nan=False)
    actual_selectivity: float = Field(ge=0, le=1, allow_inf_nan=False)
    eligible_count: int = Field(ge=0)
    requests: int = Field(gt=0)
    successes: int = Field(ge=0)
    recall_at_10: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)
    search_p50_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    search_p95_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    error_rate: float = Field(ge=0, le=1, allow_inf_nan=False)


class BenchmarkRun(BaseModel):
    id: str
    started_at: str
    finished_at: str
    rows: int = Field(gt=0)
    repeats: int = Field(gt=0)
    warmup: int = Field(gt=0)
    source_revision: str
    metrics: list[BenchmarkMetric]


def root_directory():
    return Path(os.environ.get("DASHBOARD_BENCHMARK_DIR") or DEFAULT_ROOT).resolve()


def read_json(path):
    if path.stat().st_size > 2_000_000:
        raise ValueError("Benchmark file is too large")
    return json.loads(path.read_text(encoding="utf-8"))


def load_run(run_id):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", run_id):
        raise ValueError("Invalid run ID")
    root = root_directory()
    folder = (root / run_id).resolve()
    if not folder.is_relative_to(root):
        raise ValueError("Invalid run directory")
    info_path, summary_path = folder / "run.json", folder / "summary.json"
    if any(not p.resolve().is_relative_to(root) for p in (info_path, summary_path)):
        raise ValueError("Invalid result file")
    info = read_json(info_path)
    if info["status"] != "completed" or not info["snapshot"]["verified"]:
        raise ValueError("Only verified completed benchmark runs can be displayed")
    metrics = [BenchmarkMetric.model_validate(row) for row in read_json(summary_path)]
    if not metrics or any(m.error_rate != 0 or m.successes != m.requests for m in metrics):
        raise ValueError("Incomplete measurements")
    for mode in {m.mode for m in metrics}:
        groups = {engine: {m.target_selectivity for m in metrics if m.mode == mode and m.engine == engine}
                  for engine in ("pgvector", "qdrant")}
        if not groups["pgvector"] or groups["pgvector"] != groups["qdrant"]:
            raise ValueError("Both engines must have matching measurement cases")
    return BenchmarkRun(id=run_id, started_at=info["started_at_utc"], finished_at=info["finished_at_utc"],
                        rows=info["snapshot"]["postgres_count"], repeats=info["repeats"], warmup=info["warmup"],
                        source_revision=info.get("source_revision", "unknown"), metrics=metrics)


@router.get("")
def list_runs():
    root = root_directory()
    runs = []
    if root.is_dir():
        for folder in root.iterdir():
            if not folder.is_dir():
                continue
            try:
                run = load_run(folder.name)
                runs.append(run.model_dump(exclude={"metrics"}))
            except (OSError, ValueError, KeyError, TypeError, ValidationError):
                continue
    return {"items": sorted(runs, key=lambda r: r["finished_at"], reverse=True)}


@router.get("/{run_id}", response_model=BenchmarkRun)
def get_run(run_id: str):
    try:
        return load_run(run_id)
    except (OSError, ValueError, KeyError, TypeError, ValidationError) as error:
        raise HTTPException(status_code=404, detail="완료된 벤치마크 결과를 찾을 수 없습니다.") from error
