
import argparse
import csv
import os

from sqlalchemy import create_engine, text


DATABASE_URL = os.environ["DATABASE_URL"]
engine = create_engine(DATABASE_URL)


def restore_changes(csv_path, apply=False):
    with open(csv_path, encoding="utf-8") as f:
        scenarios = list(csv.DictReader(f))

    query = text("""
        UPDATE products
        SET price = :old_price,
            stock = :old_stock
        WHERE product_id = :product_id
          AND price = :new_price
          AND stock = :new_stock
    """)

    if not apply:
        print(f"Products to restore: {len(scenarios)}")
        print("Dry run: No database changes.")
        return

    with engine.begin() as conn:
        for scenario in scenarios:
            params = {
                key: int(scenario[key])
                for key in (
                    "product_id",
                    "old_price",
                    "new_price",
                    "old_stock",
                    "new_stock",
                )
            }

            result = conn.execute(query, params)

            if result.rowcount != 1:
                raise RuntimeError(
                    f"Restore failed: {params['product_id']}"
                )

    print(f"Restored {len(scenarios)} products.")


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("csv_path")
    parser.add_argument("--apply", action="store_true")

    args = parser.parse_args()

    restore_changes(args.csv_path, args.apply)


if __name__ == "__main__":
    main()
