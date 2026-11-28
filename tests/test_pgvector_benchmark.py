"""Recall calculation uses available exact results."""
from scripts.benchmark_pgvector import recall_at_k


def test_recall_uses_available_ground_truth():
    truth = [{"product_id": 2}, {"product_id": 9}]
    assert recall_at_k([{"product_id": 2}], truth) == 0.5
    assert recall_at_k(truth, truth) == 1
    assert recall_at_k([], []) is None
