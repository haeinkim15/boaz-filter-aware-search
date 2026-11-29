"""Offline contracts with the actual team request/response models; no live DB writes."""
import json
from datetime import datetime, timezone

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.schemas import VectorSearchRequest, VectorSearchResponse
from scripts.benchmark_data import BenchmarkData, digest, load_queries, load_workload, write_json
from scripts.benchmark_metrics import quality, recall_at_k, summarize
from scripts.benchmark_search import ApiClient, request_body, run
from scripts.generate_embeddings import MODEL_NAME, MODEL_REVISION
from scripts.prepare_benchmark import prepare
from scripts.verify_benchmark_snapshot import check_product, postgres_dsn, public_url


@pytest.fixture
def bundle(tmp_path):
    products=tmp_path/"products.parquet"
    folder=tmp_path/"products_embeddings"
    folder.mkdir()
    n=16
    ids=np.arange(1,n+1,dtype=np.int64)
    v=np.zeros((n,384),dtype=np.float32)
    angles=np.linspace(0,1.5,n)
    v[:,0]=np.cos(angles)
    v[:,1]=np.sin(angles)
    pq.write_table(pa.table({"product_id":ids,"price":np.arange(1,n+1)*100,
        "stock":[0 if i%4==0 else 3 for i in range(n)],"category":["Camping" if i%2 else "Fishing" for i in range(n)]}),products)
    np.save(folder/"embeddings.npy",v)
    np.save(folder/"product_ids.npy",ids)
    write_json(folder/"embedding_metadata.json",{"row_count":n,"model_name":MODEL_NAME,
        "model_revision":MODEL_REVISION,"source_sha256":digest(products)})
    queries=tmp_path/"queries"
    queries.mkdir()
    np.save(queries/"query_vectors.npy",v[[0,8]])
    write_json(queries/"queries.json",{"model_name":MODEL_NAME,"model_revision":MODEL_REVISION,
        "queries":["camping chair","fishing rod"],"sha256":digest(queries/"query_vectors.npy")})
    return BenchmarkData(products),queries


class FakeTeamApi:
    def __init__(self,data,fail_at=None):
        self.data=data
        self.calls=[]
        self.fail_at=fail_at

    def search(self,body):
        req=VectorSearchRequest.model_validate(body)
        self.calls.append(body)
        if len(self.calls)==self.fail_at:
            raise RuntimeError("HTTP 503")
        filters={k:body[k] for k in ("min_price","max_price","in_stock","category") if k in body}
        truth=self.data.exact(req.vector,filters)
        items=[]
        for pid,score in zip(truth["ids"],truth["scores"]):
            i=self.data.index[pid]
            items.append({"product_id":pid,"parent_asin":str(pid),"name":"Fixture", "description":"Fixture",
                "price":int(self.data.price[i]),"stock":int(self.data.stock[i]),"category":str(self.data.category[i]),
                "category_path":["Sports & Outdoors",str(self.data.category[i])],"has_embedding":True,
                "updated_at":datetime.now(timezone.utc),"score":score,"distance":1-score})
        return VectorSearchResponse(engine=req.engine,mode=req.mode,k=req.k,items=items,
            timings={"encode_ms":0,"search_ms":1,"total_ms":2}).model_dump(mode="json")


def setup_run(bundle,tmp_path):
    data,queries=bundle
    workload=tmp_path/"workload"
    cases=prepare(data,queries,workload)
    snapshot=tmp_path/"snapshot.json"
    write_json(snapshot,{"verified":True,"product_hashes":data.hashes,"expected_api_url":"http://localhost:8000"})
    return data,workload,snapshot,cases


def test_team_request_and_no_obsolete_fields(bundle):
    data,_=bundle
    body=request_body({"filters":{"max_price":5000,"in_stock":True},"query":"chair"},data.vectors[0],"qdrant","ann")
    assert body["engine"]=="qdrant" and body["k"]==10 and body["max_price"]==5000
    assert not {"backend","filters","top_k","max_price_cents"}&body.keys()
    assert VectorSearchRequest.model_validate(body).ef_search==100
    with pytest.raises(ValueError):
        request_body({"filters":{},"query":"chair"},data.vectors[0],"pgvector","iterative")


def test_recall_empty_and_duplicate():
    assert recall_at_k([1,1],[1,2])==.5
    assert recall_at_k([],[1])==0
    assert recall_at_k([],[]) is None


def test_exact_filter_first_and_integer_ties(bundle):
    data,_=bundle
    truth=data.exact(data.vectors[0],{"max_price":200,"in_stock":True})
    assert truth["ids"]==[2]
    data.vectors[:]=data.vectors[0]
    assert data.exact(data.vectors[0],{})["ids"]==list(range(1,11))


def test_current_response_filter_violation_and_snapshot_mismatch(bundle):
    data,_=bundle
    case={"filters":{"max_price":500,"in_stock":True},"eligible_count":3}
    metrics=quality(data,case,[{"product_id":2,"price":900,"stock":0,"category":"Camping"}],[2,3,4])
    assert metrics["filter_violation_count"]==1 and metrics["snapshot_mismatch_count"]==1
    with pytest.raises(ValueError):
        quality(data,case,[{"product_id":"2"}],[2])


def test_shared_manifest_and_actual_selectivities(bundle,tmp_path):
    data,queries=bundle
    cases=prepare(data,queries,tmp_path/"work")
    manifest,loaded,truth,vectors=load_workload(tmp_path/"work")
    assert len(cases)==13 and loaded==cases and vectors.shape==(2,384)
    assert manifest["query_manifest"]["queries"]==["camping chair","fishing rod"]
    for case in cases:
        assert case["eligible_count"]==int(data.mask(case["filters"]).sum())
        assert len(truth[case["case_id"]]["ids"])==min(10,case["eligible_count"])
    (tmp_path/"work/truth.json").write_text("{}")
    with pytest.raises(ValueError,match="Workload changed"):
        load_workload(tmp_path/"work")


def test_query_checksum_and_model_validation(bundle):
    _,queries=bundle
    path=queries/"queries.json"
    metadata=json.loads(path.read_text())
    metadata["model_revision"]="wrong"
    write_json(path,metadata)
    with pytest.raises(ValueError,match="model"):
        load_queries(queries)


def test_four_variants_warmup_excluded_and_output(bundle,tmp_path):
    data,work,snapshot,cases=setup_run(bundle,tmp_path)
    fake=FakeTeamApi(data)
    status=run(data,work,snapshot,tmp_path/"run","http://localhost:8000",repeats=1,client=fake)
    assert status["status"]=="completed" and status["requests"]==len(cases)*4
    assert len(fake.calls)==len(cases)*4*2
    rows=[json.loads(s) for s in (tmp_path/"run/raw.jsonl").read_text(encoding="utf-8").splitlines()]
    assert all(r["repeat"]==0 for r in rows)
    assert all(r["recall_at_10"] in (None,1) for r in rows)
    assert all(r["snapshot_mismatch_count"]==0 for r in rows)
    assert len(summarize(rows))==20


def test_failed_measurement_is_retained(bundle,tmp_path):
    data,work,snapshot,cases=setup_run(bundle,tmp_path)
    fake=FakeTeamApi(data,fail_at=len(cases)*4+1)
    status=run(data,work,snapshot,tmp_path/"run","http://localhost:8000",repeats=1,client=fake)
    assert status["status"]=="completed_with_failures"
    rows=[json.loads(s) for s in (tmp_path/"run/raw.jsonl").read_text(encoding="utf-8").splitlines()]
    assert sum(not r["success"] for r in rows)==1
    assert next(r for r in rows if not r["success"])["error"]=="HTTP 503"


def test_warmup_failure_saves_abort_record(bundle,tmp_path):
    data,work,snapshot,_=setup_run(bundle,tmp_path)
    with pytest.raises(RuntimeError,match="Warmup"):
        run(data,work,snapshot,tmp_path/"run","http://localhost:8000",repeats=1,client=FakeTeamApi(data,fail_at=1))
    assert json.loads((tmp_path/"run/run.json").read_text())["status"]=="aborted"
    assert (tmp_path/"run/warmup.jsonl").stat().st_size>0


def test_unverified_snapshot_rejected(bundle,tmp_path):
    data,work,snapshot,_=setup_run(bundle,tmp_path)
    write_json(snapshot,{"verified":False})
    with pytest.raises(ValueError,match="Verify"):
        run(data,work,snapshot,tmp_path/"run","http://localhost:8000",client=FakeTeamApi(data))


def test_wrong_exact_scores_abort_before_measurement(bundle,tmp_path):
    data,work,snapshot,_=setup_run(bundle,tmp_path)
    class BadExact(FakeTeamApi):
        def search(self,body):
            result=super().search(body)
            if body["mode"]=="exact" and result["items"]:
                result["items"][0]["score"]-=.2
            return result
    with pytest.raises(RuntimeError,match="exact reference"):
        run(data,work,snapshot,tmp_path/"run","http://localhost:8000",client=BadExact(data))
    assert (tmp_path/"run/raw.jsonl").stat().st_size==0


def test_http_transport_uses_existing_endpoint_and_schema(bundle,monkeypatch):
    import http.client
    from types import SimpleNamespace
    data,_=bundle
    body=request_body({"filters":{},"query":"chair"},data.vectors[0],"qdrant","exact")
    payload=FakeTeamApi(data).search(body)
    seen=[]
    class Connection:
        def __init__(self,*args,**kwargs):
            pass
        def request(self,method,path,raw,headers):
            seen.append((method,path,json.loads(raw),headers))
        def getresponse(self):
            return SimpleNamespace(status=200,read=lambda:json.dumps(payload).encode())
        def close(self):
            pass
    monkeypatch.setattr(http.client,"HTTPConnection",Connection)
    response=ApiClient("http://localhost:8000").search(body)
    assert seen[0][0:2]==("POST","/api/search")
    assert seen[0][2]["engine"]=="qdrant" and response["items"][0]["product_id"]==1
    assert response["timings"]["total_ms"]==2


def test_snapshot_checks_and_dsn(bundle):
    data,_=bundle
    check_product(data,2,200,3,"Camping",data.vectors[1])
    with pytest.raises(ValueError,match="Metadata"):
        check_product(data,2,201,3,"Camping",data.vectors[1])
    assert postgres_dsn("postgresql+psycopg://user@localhost/db")=="postgresql://user@localhost/db"
    with pytest.raises(ValueError):
        postgres_dsn("")
    with pytest.raises(ValueError,match="Vector"):
        check_product(data,2,200,3,"Camping",data.vectors[5])
    assert public_url("https://user:secret@localhost:6333/path?token=secret")=="https://localhost:6333/path"


@pytest.mark.parametrize("url",["ftp://localhost","http://user:secret@localhost","http://localhost?token=x"])
def test_client_refuses_credential_urls(url):
    with pytest.raises(ValueError):
        ApiClient(url)
