"""Benchmark the existing /api/search endpoint; never create or mutate databases."""
import argparse
import csv
from datetime import datetime, timezone
import http.client
import json
import platform
import random
from pathlib import Path
from time import perf_counter
from urllib.parse import urlsplit

import numpy as np

from app.schemas import VectorSearchRequest, VectorSearchResponse
from scripts.benchmark_data import BenchmarkData, digest, load_workload, read_json, require, write_json
from scripts.benchmark_metrics import quality, summarize

VARIANTS = [("pgvector","exact"),("pgvector","ann"),("qdrant","exact"),("qdrant","ann")]


def request_body(case, vector, engine, mode, ef_search=100, include_encoding=False):
    body={"engine":engine,"mode":mode,"k":10,"ef_search":ef_search,**case["filters"]}
    body.update({"query":case["query"]} if include_encoding else {"vector":vector.tolist()})
    return VectorSearchRequest.model_validate(body).model_dump(exclude_none=True)


class ApiClient:
    """One persistent HTTP connection. No retry hiding failed requests."""
    def __init__(self, url, timeout=35):
        parts=urlsplit(url)
        require(parts.scheme in ("http","https") and bool(parts.hostname),"Invalid API URL")
        require(parts.username is None and parts.password is None and not parts.query and not parts.fragment,
                "Use a base URL without credentials, query or fragment")
        connection=http.client.HTTPSConnection if parts.scheme=="https" else http.client.HTTPConnection
        self.connection=connection(parts.hostname,parts.port,timeout=timeout)
        self.path=parts.path.rstrip("/")+"/api/search"

    def search(self, body):
        try:
            self.connection.request("POST",self.path,json.dumps(body,allow_nan=False).encode("utf-8"),
                                    {"Content-Type":"application/json"})
            response=self.connection.getresponse()
            raw=response.read()
            if response.status != 200:
                raise RuntimeError(f"HTTP {response.status}")
            return VectorSearchResponse.model_validate_json(raw).model_dump(mode="json")
        except Exception:
            self.connection.close()
            raise

    def close(self):
        self.connection.close()


def observe(client, data, case, truth, vector, engine, mode, repeat, ef_search, include_encoding):
    record={**case,"engine":engine,"mode":mode,"repeat":repeat,"success":False,"error":None}
    body=request_body(case,vector,engine,mode,ef_search,include_encoding)
    start=perf_counter()
    try:
        payload=client.search(body)
        record["client_ms"]=(perf_counter()-start)*1000
        require(payload["engine"]==engine and payload["mode"]==mode and payload["k"]==10,"Response identity mismatch")
        require(len(payload["items"])<=10,"Too many returned items")
        require(all(np.isfinite(v) and v>=0 for v in payload["timings"].values()),"Invalid timings")
        require(all(np.isfinite(item["score"]) and np.isfinite(item["distance"]) for item in payload["items"]),"Invalid scores")
        record.update(payload["timings"])
        record["items"]=payload["items"]
        record["unavailable_count"]=payload["unavailable_count"]
        record.update(quality(data,case,payload["items"],truth["ids"]))
        if mode=="exact":
            # Strict ID Recall is still reported. Float32 boundary ties may differ.
            record["exact_control_ok"]=(len(payload["items"])==len(truth["ids"])
                and not any(record[k] for k in ("duplicate_count","unknown_id_count","filter_violation_count","snapshot_mismatch_count"))
                and np.allclose([item["score"] for item in payload["items"]],truth["scores"],atol=1e-5,rtol=0))
        record["success"]=True
    except Exception as error:
        record.setdefault("client_ms",(perf_counter()-start)*1000)
        record["error"]=str(error) if isinstance(error,RuntimeError) and str(error).startswith("HTTP ") else type(error).__name__
    return record


def write_summary(output, records):
    summary=summarize(records)
    write_json(output/"summary.json",summary)
    if summary:
        with (output/"summary.csv").open("w",newline="",encoding="utf-8") as stream:
            writer=csv.DictWriter(stream,fieldnames=list(summary[0]))
            writer.writeheader()
            writer.writerows(summary)


def run(data, workload, snapshot, output, url, repeats=5, warmup=1, seed=42, ef_search=100,
        include_encoding=False, source_revision="unknown", client=None):
    require(repeats>=1 and warmup>=1,"Positive repeats and at least one warmup are required")
    manifest,cases,truth,vectors=load_workload(workload)
    require(manifest["product_hashes"]==data.hashes,"Workload/bundle mismatch")
    verification=read_json(snapshot)
    require(verification.get("verified") is True and verification["product_hashes"]==data.hashes,"Verify both live databases first")
    require(verification["expected_api_url"]==url.rstrip("/"),"API URL differs from verification configuration")
    output=Path(output)
    output.mkdir(parents=True,exist_ok=False)
    run_info={"status":"running","started_at_utc":datetime.now(timezone.utc).isoformat(),
        "source_revision":source_revision,"workload_sha256":digest(Path(workload)/"manifest.json"),
        "snapshot":verification,"api_url":url,"repeats":repeats,"warmup":warmup,"seed":seed,
        "ef_search":ef_search,"variants":VARIANTS,"concurrency":1,"python":platform.python_version(),
        "platform":platform.platform(),"scope":"HTTP with query/model cache" if include_encoding else "HTTP with precomputed query vectors",
        "notes":"search_ms excludes product hydration; total_ms includes hydration; client_ms includes response parse/schema validation. No exact OS or protocol call count is inferred. pgvector ANN uses the team's strict_order setting. Snapshot is not a lock: keep writes stopped."}
    write_json(output/"run.json",run_info)
    records=[]
    rng=random.Random(seed)
    owns_client=client is None
    client=client or ApiClient(url)
    try:
        with (output/"raw.jsonl").open("w",encoding="utf-8") as raw, (output/"warmup.jsonl").open("w",encoding="utf-8") as warm:
            for repeat in range(-warmup,repeats):
                jobs=[(case,e,m) for case in cases for e,m in VARIANTS]
                rng.shuffle(jobs)
                for case,engine,mode in jobs:
                    record=observe(client,data,case,truth[case["case_id"]],vectors[case["query_index"]],
                                   engine,mode,repeat,ef_search,include_encoding)
                    stream=warm if repeat<0 else raw
                    stream.write(json.dumps(record,ensure_ascii=False,allow_nan=False)+"\n")
                    stream.flush()
                    if repeat>=0:
                        records.append(record)
                    if repeat<0 and (not record["success"] or record.get("exact_control_ok") is False):
                        raise RuntimeError("Warmup or exact reference validation failed; inspect warmup.jsonl")
                print(f"Repeat {repeat}: {len(jobs)} requests",flush=True)
        valid=all(r["success"] and r.get("exact_control_ok",True) and
                  not any(r.get(k,0) for k in ("unknown_id_count","filter_violation_count","duplicate_count","snapshot_mismatch_count","unavailable_count"))
                  for r in records)
        run_info["status"]="completed" if valid else "completed_with_failures"
    except Exception:
        run_info["status"]="aborted"
        raise
    finally:
        if owns_client:
            client.close()
        run_info.update(finished_at_utc=datetime.now(timezone.utc).isoformat(),requests=len(records),
                        successful_requests=sum(r["success"] for r in records))
        write_json(output/"run.json",run_info)
        write_summary(output,records)
    return run_info


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data",default="data/processed/products_30000.parquet")
    p.add_argument("--workload",default="data/benchmarks/workload")
    p.add_argument("--snapshot",default="data/benchmarks/snapshot.json")
    p.add_argument("--output",required=True)
    p.add_argument("--url",default="http://127.0.0.1:8000")
    p.add_argument("--repeats",type=int,default=5)
    p.add_argument("--warmup",type=int,default=1)
    p.add_argument("--seed",type=int,default=42)
    p.add_argument("--ef-search",type=int,default=100)
    p.add_argument("--include-encoding",action="store_true")
    p.add_argument("--source-revision",default="unknown",help="Actual git rev-parse HEAD of the running server")
    a=p.parse_args()
    result=run(BenchmarkData(a.data),a.workload,a.snapshot,a.output,a.url,a.repeats,a.warmup,a.seed,
               a.ef_search,a.include_encoding,a.source_revision)
    if result["status"]!="completed":
        raise SystemExit("Failures or consistency violations recorded; inspect the run before comparing performance")


if __name__=="__main__":
    main()
