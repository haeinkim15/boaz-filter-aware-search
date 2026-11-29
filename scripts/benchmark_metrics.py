"""Metrics for the actual team API; product IDs remain integers."""
import numpy as np


def matches(item, filters):
    return ((filters.get("min_price") is None or item["price"] >= filters["min_price"])
        and (filters.get("max_price") is None or item["price"] <= filters["max_price"])
        and (filters.get("in_stock") is None or (item["stock"] > 0) == filters["in_stock"])
        and (filters.get("category") is None or item["category"] == filters["category"]))


def recall_at_k(ids, truth):
    return len(set(ids) & set(truth))/len(set(truth)) if truth else None


def quality(data, case, items, truth):
    ids = [item["product_id"] for item in items]
    if any(type(pid) is not int for pid in ids):
        raise ValueError("API product_id must be integer")
    mismatch = 0
    unknown = 0
    for item in items:
        row = data.index.get(item["product_id"])
        if row is None:
            unknown += 1
            continue
        mismatch += int((item["price"],item["stock"],item["category"]) !=
                        (int(data.price[row]),int(data.stock[row]),str(data.category[row])))
    expected = min(10, case["eligible_count"])
    return {"recall_at_10":recall_at_k(ids,truth), "returned_count":len(ids),
        "fill_rate":min(len(set(ids)),expected)/expected if expected else None,
        "duplicate_count":len(ids)-len(set(ids)),"unknown_id_count":unknown,
        "filter_violation_count":sum(not matches(item,case["filters"]) for item in items),
        "snapshot_mismatch_count":mismatch,
        "empty_correct":not ids if expected == 0 else None}


def percentile(values, q):
    return float(np.percentile(values,q)) if values else None


def summarize(rows):
    groups = {}
    for row in rows:
        if row["kind"] == "main":
            groups.setdefault((row["engine"],row["mode"],row["target_selectivity"]),[]).append(row)
    output = []
    for (engine,mode,target), group in sorted(groups.items()):
        ok = [r for r in group if r["success"]]
        recalls = [r["recall_at_10"] for r in ok if r["recall_at_10"] is not None]
        entry = {"engine":engine,"mode":mode,"target_selectivity":target,
                 "actual_selectivity":group[0]["actual_selectivity"],"eligible_count":group[0]["eligible_count"],
                 "requests":len(group),"successes":len(ok),"error_rate":1-len(ok)/len(group),
                 "recall_at_10":float(np.mean(recalls)) if recalls else None,
                 "attempt_p95_ms":percentile([r["client_ms"] for r in group],95)}
        for field in ["client_ms","encode_ms","search_ms","total_ms"]:
            for q in (50,95):
                entry[field.replace("_ms",f"_p{q}_ms")] = percentile([r[field] for r in ok],q)
        for field in ["filter_violation_count","duplicate_count","unknown_id_count","snapshot_mismatch_count","unavailable_count"]:
            entry[field] = sum(r[field] for r in ok)
        output.append(entry)
    return output
