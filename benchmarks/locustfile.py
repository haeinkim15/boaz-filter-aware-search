"""Load test the existing API; run each engine/mode separately."""
import json
import os
from pathlib import Path
import random

import numpy as np
from locust import HttpUser, task, between

work=Path(os.environ.get("BENCH_WORKLOAD","data/benchmarks/workload"))
manifest=json.loads((work/"manifest.json").read_text(encoding="utf-8"))
import hashlib
for name,expected in manifest["files"].items():
    if hashlib.sha256((work/name).read_bytes()).hexdigest()!=expected:
        raise ValueError(f"Workload checksum mismatch: {name}")
cases=[c for c in json.loads((work/"cases.json").read_text(encoding="utf-8")) if c["kind"]=="main"]
vectors=np.load(work/"query_vectors.npy",allow_pickle=False)
engine=os.environ.get("BENCH_ENGINE","pgvector")
mode=os.environ.get("BENCH_MODE","ann")
ef=int(os.environ.get("BENCH_EF_SEARCH","100"))
if engine not in ("pgvector","qdrant") or mode not in ("exact","ann") or not 1<=ef<=1000:
    raise ValueError("Invalid benchmark engine/mode/ef_search")


class SearchUser(HttpUser):
    wait_time=between(.05,.1)

    @task
    def search(self):
        c=random.choice(cases)
        body={"engine":engine,"mode":mode,"k":10,"ef_search":ef,
              "vector":vectors[c["query_index"]].tolist(),**c["filters"]}
        with self.client.post("/api/search",json=body,
            name=f"{engine}/{mode}/s={c['target_selectivity']}",catch_response=True) as response:
            if response.status_code!=200:
                response.failure(f"HTTP {response.status_code}")
                return
            try:
                payload=response.json()
                if not isinstance(payload["items"],list) or payload["engine"]!=engine or payload["mode"]!=mode:
                    raise ValueError("Unexpected response")
                if payload["unavailable_count"]:
                    response.failure("Unavailable products in static workload")
            except (KeyError,TypeError,ValueError):
                response.failure("Invalid team API response")
