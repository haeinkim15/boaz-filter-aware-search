import os
import random 
import argparse
import csv
from pathlib import Path
from datetime import datetime

from sqlalchemy import create_engine, text


def get_engine():
    return create_engine(os.environ["DATABASE_URL"])

SEED = 42
PRICE_THRESHOLD=5000
SAMPLES_PER_SCENARIO = 10


def load_products():
    """임베딩이 존재하는 실험 대상 상품 조회"""

    query = text("""
        SELECT product_id, name, price, stock, category
        FROM products
        WHERE embedding IS NOT NULL
        ORDER BY product_id
    """)

    with get_engine().connect() as conn:
        products = conn.execute(query).mappings().all()

    return products


#변경 시나리오 생성함수 추가
def generate_scenarios(products):
    rng = random.Random(SEED)

    scenarios = []
    selected_ids = set()

    # 시나리오별 후보 상품 분류
    candidates = {
        "price_decrease": [
            p for p in products
            if p["price"] > PRICE_THRESHOLD
            and p["stock"] > 0
        ],

        "price_increase": [
            p for p in products
            if p["price"] <= PRICE_THRESHOLD
            and p["stock"] > 0
        ],

        "out_of_stock": [
            p for p in products
            if p["price"] <= PRICE_THRESHOLD
            and p["stock"] > 0
        ],

        "restock": [
            p for p in products
            if p["price"] <= PRICE_THRESHOLD
            and p["stock"] == 0
        ],
    }

    for scenario_type, pool in candidates.items():

        # 이미 선택된 상품 제외
        available = [
            p for p in pool
            if p["product_id"] not in selected_ids
        ]

        count = min(SAMPLES_PER_SCENARIO, len(available))
        selected = rng.sample(available, count)

        for product in selected:
            new_price = product["price"]
            new_stock = product["stock"]

            if scenario_type == "price_decrease":
                new_price = 4000

            elif scenario_type == "price_increase":
                new_price = 6000

            elif scenario_type == "out_of_stock":
                new_stock = 0

            elif scenario_type == "restock":
                new_stock = 10

            scenarios.append({
                "scenario": scenario_type,
                "product_id": product["product_id"],
                "category": product["category"],
                "old_price": product["price"],
                "new_price": new_price,
                "old_stock": product["stock"],
                "new_stock": new_stock,
            })

            selected_ids.add(product["product_id"])

    return scenarios


def apply_changes(scenarios):
    query = text("""
        UPDATE products
        SET price = :new_price,
            stock = :new_stock
        WHERE product_id = :product_id
          AND price = :old_price
          AND stock = :old_stock
    """)

    with get_engine().begin() as conn:
        for scenario in scenarios:
            result = conn.execute(query, scenario)

            if result.rowcount != 1:
                raise RuntimeError(
                    f"Update failed: {scenario['product_id']}"
                )

    print(f"Successfully updated {len(scenarios)} products.")


def save_scenarios(scenarios):
    if not scenarios:
        raise ValueError("No scenarios to save.")

    output_dir = Path("data/changes")
    output_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime(
        "%Y%m%d_%H%M%S_%f"
    )

    output_path = output_dir / f"changes_{timestamp}.csv"

    with output_path.open(
        "x", newline="", encoding="utf-8"
    ) as f:

        writer = csv.DictWriter(
            f,
            fieldnames=[
                "scenario",
                "product_id",
                "category",
                "old_price",
                "new_price",
                "old_stock",
                "new_stock",
            ],
        )

        writer.writeheader()
        writer.writerows(scenarios)

    print(f"Saved scenarios to: {output_path}")

    return output_path




def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    products = load_products()
    scenarios = generate_scenarios(products)

    print(f"Total products: {len(products)}")
    print(f"Total scenarios: {len(scenarios)}")

    for scenario in scenarios:
        print(scenario)

    save_scenarios(scenarios)

    if args.apply:
        apply_changes(scenarios)
    else:
        print("Dry run: No database changes.")


if __name__ == "__main__":
    main()
