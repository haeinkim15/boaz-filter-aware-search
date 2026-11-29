"""Reuse the team's query manifest; generate filters and exact truth offline."""
import argparse
import shutil
from pathlib import Path

import numpy as np

from scripts.benchmark_data import BenchmarkData, digest, load_queries, write_json


def choose_filters(data):
    candidates = []
    for category in [None] + sorted(set(data.category)):
        filters = {"in_stock": True}
        if category is not None:
            filters["category"] = str(category)
        prices, counts = np.unique(data.price[data.mask(filters)], return_counts=True)
        for price, count in zip(prices, np.cumsum(counts)):
            candidates.append((int(count), {**filters, "max_price": int(price)}))
    if not candidates:
        raise ValueError("No in-stock products")
    result = [(1., {}, len(data.ids))]
    for target in (.5, .1, .01, .001):
        count, filters = min(candidates, key=lambda x: (abs(x[0]/len(data.ids)-target),
                          x[1].get("category", ""), x[1]["max_price"]))
        result.append((target, filters, count))
    return result


def prepare(data, queries, output):
    manifest, vectors = load_queries(queries)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    cases = []
    for target, filters, count in choose_filters(data):
        for i, query in enumerate(manifest["queries"]):
            cases.append({"case_id": f"s{target:g}-q{i:02d}", "kind": "main", "query_index": i,
                          "query": query, "target_selectivity": target, "actual_selectivity": count/len(data.ids),
                          "eligible_count": count, "filters": filters})
    for label, filters in [("under-50", {"max_price":5000,"in_stock":True}),
                           ("zero", {"category":"__D_BENCHMARK_ABSENT__"}),
                           ("out-of-stock", {"max_price":5000,"in_stock":False})]:
        count = int(data.mask(filters).sum())
        cases.append({"case_id":label,"kind":"edge","query_index":0,"query":manifest["queries"][0],
                      "target_selectivity":None,"actual_selectivity":count/len(data.ids),
                      "eligible_count":count,"filters":filters})
    truth = {c["case_id"]: data.exact(vectors[c["query_index"]], c["filters"]) for c in cases}
    write_json(output/"cases.json", cases)
    write_json(output/"truth.json", truth)
    shutil.copyfile(Path(queries)/"query_vectors.npy", output/"query_vectors.npy")
    shutil.copyfile(Path(queries)/"queries.json", output/"queries.json")
    write_json(output/"manifest.json", {"protocol":"team-api-v1", "rows":len(data.ids),
        "product_hashes":data.hashes,"query_manifest":manifest,"k":10,
        "truth":"float64 cosine; filter first; integer product_id tie break",
        "files":{name:digest(output/name) for name in ["cases.json","truth.json","queries.json","query_vectors.npy"]}})
    return cases


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", default="data/processed/products_30000.parquet")
    p.add_argument("--queries", default="data/queries")
    p.add_argument("--output", default="data/benchmarks/workload")
    args = p.parse_args()
    cases = prepare(BenchmarkData(args.data), args.queries, args.output)
    print(f"Prepared {len(cases)} cases; no database writes")
    for c in cases:
        if c["kind"] == "main" and c["query_index"] == 0:
            print(c["actual_selectivity"], c["eligible_count"], c["filters"])


if __name__ == "__main__":
    main()
