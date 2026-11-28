"""Core B search filter contracts."""
import pytest
from scripts.search_pgvector import SearchFilters


def test_filter_parameters_are_bound_and_match_catalog_meaning():
    where, values = SearchFilters(5000, True, "' OR TRUE --").sql()
    assert where == "price <= %s AND stock > 0 AND category = %s"
    assert values == [5000, "' OR TRUE --"]
    assert SearchFilters(in_stock=False).sql() == ("stock = 0", [])
    assert SearchFilters().sql() == ("TRUE", [])
    assert SearchFilters(min_price=1000, max_price=5000).sql() == (
        "price >= %s AND price <= %s", [1000, 5000])


@pytest.mark.parametrize("filters", [
    SearchFilters(min_price=6000, max_price=5000), SearchFilters(max_price=True),
    SearchFilters(max_price=0), SearchFilters(in_stock="yes"),
])
def test_invalid_search_filters_fail_before_sql(filters):
    with pytest.raises(ValueError):
        filters.sql()
