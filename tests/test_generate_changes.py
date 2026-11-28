
from collections import Counter

from scripts.generate_changes import generate_scenarios


def make_products():
    products = []

    for i in range(120):
        if i < 40:
            price, stock = 7000, 20
        elif i < 80:
            price, stock = 3000, 20
        else:
            price, stock = 3000, 0

        products.append({
            "product_id": i + 1,
            "name": f"Product {i + 1}",
            "category": "Camping & Hiking",
            "price": price,
            "stock": stock,
        })

    return products


# 총 40개 시나리오 생성 확인
def test_scenario_count():
    scenarios = generate_scenarios(make_products())
    assert len(scenarios) == 40


# 시나리오별 10개 생성 확인
def test_scenario_distribution():
    scenarios = generate_scenarios(make_products())
    counts = Counter(s["scenario"] for s in scenarios)

    assert counts == {
        "price_decrease": 10,
        "price_increase": 10,
        "out_of_stock": 10,
        "restock": 10,
    }


# 상품 ID 중복 방지 확인
def test_unique_product_ids():
    scenarios = generate_scenarios(make_products())
    ids = [s["product_id"] for s in scenarios]

    assert len(ids) == len(set(ids))


# 실험 재현성 확인
def test_reproducibility():
    first = generate_scenarios(make_products())
    second = generate_scenarios(make_products())

    assert first == second


# 변경 전후 필터 충족 여부 확인
def test_filter_transition():
    scenarios = generate_scenarios(make_products())

    for s in scenarios:
        before = (
            s["old_price"] <= 5000
            and s["old_stock"] > 0
        )

        after = (
            s["new_price"] <= 5000
            and s["new_stock"] > 0
        )

        assert before != after
