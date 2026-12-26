import json
from datetime import datetime, timezone
from secrets import token_urlsafe
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.main import app, get_repository
from app.products import ProductConflict, ProductRepository
from app.schemas import ProductFilters, ProductPage, ProductRead

PRODUCT = {
    "product_id": 7,
    "parent_asin": "BOAZ-DEMO-7",
    "name": "Demo tent",
    "description": "A two-person tent.",
    "price": 4999,
    "stock": 3,
    "category_path": ["Sports & Outdoors", "Camping & Hiking", "Tents"],
}
READ_PRODUCT = ProductRead(
    **PRODUCT,
    category="Tents",
    has_embedding=False,
    updated_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
)
VECTOR = [1] + [0] * 383


@pytest.fixture
def api(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    token = token_urlsafe(32)
    monkeypatch.setenv("BOAZ_WRITE_TOKEN", token)
    repo = Mock(spec=ProductRepository)
    app.dependency_overrides[get_repository] = lambda: repo
    try:
        with TestClient(app, headers={"Authorization": f"Bearer {token}"}) as client:
            yield client, repo
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("authorization", [None, "Bearer wrong", "Basic Zm9vOmJhcg=="])
def test_all_product_mutations_require_a_valid_token(api, authorization):
    client, repo = api
    client.headers.pop("Authorization")
    if authorization is not None:
        client.headers["Authorization"] = authorization

    for response in (
        client.post("/api/products", json=PRODUCT),
        client.patch("/api/products/7", json={"stock": 0}),
        client.delete("/api/products/7"),
    ):
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"
    assert not repo.mock_calls


def test_product_mutations_are_disabled_without_a_configured_token(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("BOAZ_WRITE_TOKEN", raising=False)
    with TestClient(app) as client:
        assert client.post("/api/products", json=PRODUCT).status_code == 403
        assert client.patch("/api/products/7", json={"stock": 0}).status_code == 403
        assert client.delete("/api/products/7").status_code == 403
        assert client.get("/catalog").status_code == 200


@pytest.mark.parametrize("extra", [{}, {"embedding": None}, {"embedding": VECTOR}])
def test_create_validates_and_omits_raw_vectors_from_response(api, extra):
    client, repo = api
    repo.create.return_value = READ_PRODUCT.model_copy(update={"has_embedding": bool(extra.get("embedding"))})

    response = client.post("/api/products", json={**PRODUCT, "name": "  Demo tent  ", **extra})

    assert response.status_code == 201
    assert response.headers["Location"] == "/api/products/7"
    assert response.json()["has_embedding"] is bool(extra.get("embedding"))
    assert "embedding" not in response.json()
    submitted = repo.create.call_args.args[0].insert_values()
    assert submitted["name"] == "Demo tent"
    assert submitted["category"] == "Tents"
    assert submitted["embedding"] == extra.get("embedding")


@pytest.mark.parametrize(
    "extra",
    [
        {"product_id": 2**31}, {"product_id": True}, {"price": 0}, {"price": "4999"}, {"stock": -1},
        {"name": " \t "}, {"description": "bad\0description"}, {"category_path": []}, {"category_path": [" "]},
        {"category": "Incorrect"}, {"embedding": [1, 0]}, {"embedding": [0] * 384},
        {"embedding": [1e100] + [0] * 383}, {"embedding": [float("nan")] + [0] * 383},
    ],
)
def test_rejects_invalid_create_before_repository_call(api, extra):
    client, repo = api
    response = client.post(
        "/api/products",
        content=json.dumps({**PRODUCT, **extra}),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json()["detail"]
    repo.create.assert_not_called()


def test_list_parses_filters_and_page_boundary(api):
    client, repo = api
    repo.list.return_value = ProductPage(items=[READ_PRODUCT], limit=20, offset=20, has_more=False)

    response = client.get(
        "/api/products?category=Tents&min_price=4999&max_price=4999&in_stock=false&limit=20&offset=20"
    )

    assert response.status_code == 200
    assert response.json()["items"][0]["product_id"] == 7
    assert response.json()["has_more"] is False
    repo.list.assert_called_once_with(
        ProductFilters(category="Tents", min_price=4999, max_price=4999, in_stock=False, limit=20, offset=20)
    )


@pytest.mark.parametrize("query", ["min_price=5&max_price=4", "offset=-1", "limit=101", "unused=true"])
def test_rejects_invalid_list_queries(api, query):
    client, repo = api
    assert client.get(f"/api/products?{query}").status_code == 422
    repo.list.assert_not_called()


def test_detail_update_and_delete(api):
    client, repo = api
    repo.get.return_value = READ_PRODUCT
    repo.update.return_value = READ_PRODUCT.model_copy(update={"stock": 0})
    repo.delete.return_value = True

    assert client.get("/api/products/7").json()["updated_at"] == "2026-01-02T00:00:00+00:00"
    assert client.patch("/api/products/7", json={"stock": 0}).json()["stock"] == 0
    repo.update.assert_called_once_with(7, {"stock": 0})
    response = client.delete("/api/products/7")
    assert response.status_code == 204
    assert response.content == b""


@pytest.mark.parametrize("changes", [{}, {"price": None}, {"stock": None}, {"stock": -1}, {"name": "Other"}])
def test_rejects_invalid_patches(api, changes):
    client, repo = api
    assert client.patch("/api/products/7", json=changes).status_code == 422
    repo.update.assert_not_called()


def test_missing_product_and_conflict_statuses(api):
    client, repo = api
    repo.get.return_value = None
    repo.update.return_value = None
    repo.delete.return_value = False

    assert client.get("/api/products/8").status_code == 404
    assert client.patch("/api/products/8", json={"price": 100}).status_code == 404
    assert client.delete("/api/products/8").status_code == 404

    repo.create.side_effect = ProductConflict("Duplicate product.")
    repo.delete.side_effect = ProductConflict("Product has change history.")
    assert client.post("/api/products", json=PRODUCT).status_code == 409
    assert client.delete("/api/products/7").json() == {"detail": "Product has change history."}
    assert client.delete("/api/products/7").status_code == 409


def test_web_and_swagger_start_without_postgresql(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("BOAZ_WRITE_TOKEN", raising=False)
    with TestClient(app) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert "검색 성능 비교" in page.text
        assert "상품 카탈로그" in client.get("/catalog").text
        assert client.get("/static/products.js").status_code == 200
        assert client.get("/static/styles.css").status_code == 200
        assert client.get("/docs").status_code == 200
        assert set(client.get("/openapi.json").json()["paths"]) == {
            "/api/products",
            "/api/products/{product_id}",
            "/api/search",
            "/api/search/compare",
            "/api/categories",
            "/api/categories/filters",
        }
        assert client.get("/api/products").status_code == 503
