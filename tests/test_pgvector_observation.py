"""B measurement delegates all mutations to the common A tools."""
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from scripts import observe_pgvector_changes as observer


def setup_observer(monkeypatch):
    scenarios = [
        dict(product_id=1, scenario="price_decrease", old_price=7000, new_price=4000, old_stock=1, new_stock=1),
        dict(product_id=2, scenario="price_increase", old_price=4000, new_price=6000, old_stock=1, new_stock=1),
        dict(product_id=3, scenario="out_of_stock", old_price=4000, new_price=4000, old_stock=1, new_stock=0),
        dict(product_id=4, scenario="restock", old_price=4000, new_price=4000, old_stock=0, new_stock=10),
    ]
    state = {row["product_id"]: (row["old_price"], row["old_stock"]) for row in scenarios}
    vectors = {pid: np.eye(1, 384, pid, dtype=np.float32)[0] for pid in state}
    reader = Mock()
    def execute(sql, params):
        pid = params[0]
        assert sql.startswith("SELECT")
        row = (*state[pid], vectors[pid]) if "embedding" in sql else state[pid]
        return SimpleNamespace(fetchone=lambda: row)
    reader.execute.side_effect = execute
    client = Mock()
    def search(vector, filters, **options):
        pid = int(np.argmax(vector))
        price, stock = state[pid]
        return [{"product_id": pid}] if price <= filters.max_price and stock > 0 else []
    client.search.side_effect = search
    monkeypatch.setattr(observer, "PgvectorSearch", lambda conn: client)
    def apply(rows):
        for row in rows:
            state[row["product_id"]] = (row["new_price"], row["new_stock"])
    def restore(path, apply):
        for row in scenarios:
            state[row["product_id"]] = (row["old_price"], row["old_stock"])
    return scenarios, reader, client, Mock(side_effect=apply), Mock(side_effect=restore), state


def test_four_common_scenarios_are_observed_and_restored(monkeypatch):
    rows, reader, client, apply, restore, state = setup_observer(monkeypatch)
    records = observer.observe_changes(reader, rows, "a.csv", apply_fn=apply, restore_fn=restore)
    apply.assert_called_once_with(rows)
    restore.assert_called_once_with("a.csv", apply=True)
    assert [r["status"] for r in records] == ["included", "excluded", "excluded", "included"]
    assert state[3] == (4000, 1)


def test_observation_failure_still_uses_a_restore(monkeypatch):
    rows, reader, client, apply, restore, state = setup_observer(monkeypatch)
    original = client.search.side_effect
    def invalid_search(vector, filters, **options):
        if apply.called and int(np.argmax(vector)) == 2:
            return [{"product_id": 2}]
        return original(vector, filters, **options)
    client.search.side_effect = invalid_search
    with pytest.raises(ValueError, match="violating"):
        observer.observe_changes(reader, rows, "a.csv", apply_fn=apply, restore_fn=restore)
    restore.assert_called_once_with("a.csv", apply=True)
    assert state[2] == (4000, 1)


def test_a_apply_failure_does_not_restore_an_unapplied_batch(monkeypatch):
    rows, reader, client, apply, restore, state = setup_observer(monkeypatch)
    apply.side_effect = RuntimeError("A transaction rolled back")
    with pytest.raises(RuntimeError):
        observer.observe_changes(reader, rows, "a.csv", apply_fn=apply, restore_fn=restore)
    restore.assert_not_called()

