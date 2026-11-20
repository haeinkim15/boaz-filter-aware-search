"""Prepare reproducible product datasets for the search benchmark."""

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq


DATA_DIR = Path(__file__).resolve().parents[1] / "data"
BENCHMARK_SIZE = 30_000
SAMPLE_SIZE = 1_000
SEED = 42
MAX_PRICE_CENTS = 2**31 - 1
ROOT_CATEGORY = "Sports & Outdoors"
CAMPING_CATEGORY = "Camping & Hiking"
INPUT_COLUMNS = ["parent_asin", "title", "description", "features", "price", "categories"]
PRODUCT_SCHEMA = pa.schema(
    [
        ("product_id", pa.int32()),
        ("parent_asin", pa.string()),
        ("name", pa.string()),
        ("description", pa.string()),
        ("price", pa.int32()),
        ("category", pa.string()),
        ("stock", pa.int32()),
        ("category_path", pa.list_(pa.string())),
    ]
)


def clean_parts(parts):
    return [part for value in (parts or []) if value and (part := value.strip())]


def price_in_cents(value):
    try:
        dollars = Decimal((value or "").strip())
    except InvalidOperation:
        return None
    if not dollars.is_finite() or not 0 < dollars <= Decimal(MAX_PRICE_CENTS).scaleb(-2):
        return None
    cents = int((dollars * 100).to_integral_value(rounding=ROUND_HALF_UP))
    return cents if cents > 0 else None


def load_products(paths):
    products_by_asin = {}
    counts = Counter()
    for path in paths:
        source = pq.ParquetFile(path)
        missing = set(INPUT_COLUMNS) - set(source.schema_arrow.names)
        if missing:
            raise ValueError(f"{path.name}: missing columns: {', '.join(sorted(missing))}")

        for batch in source.iter_batches(columns=INPUT_COLUMNS, batch_size=16_384):
            for row in batch.to_pylist():
                counts["source_rows"] += 1
                asin = (row["parent_asin"] or "").strip()
                name = (row["title"] or "").strip()
                if not asin or not name:
                    counts["missing_asin_or_name"] += 1
                    continue
                text = clean_parts(row["description"]) or clean_parts(row["features"])
                if not text:
                    counts["missing_description_and_features"] += 1
                    continue
                price = price_in_cents(row["price"])
                if price is None:
                    counts["invalid_price"] += 1
                    continue
                category_path = clean_parts(row["categories"])
                if not category_path:
                    counts["missing_category"] += 1
                    continue
                if asin in products_by_asin:
                    counts["duplicate_asin"] += 1
                    continue

                # Use the second level below Sports & Outdoors when available.
                subcategories = category_path
                if category_path[0] == ROOT_CATEGORY and len(category_path) > 1:
                    subcategories = category_path[1:]
                products_by_asin[asin] = {
                    "parent_asin": asin,
                    "name": name,
                    "description": " ".join(text),
                    "price": price,
                    "category": subcategories[min(1, len(subcategories) - 1)],
                    "category_path": category_path,
                }

    return [products_by_asin[asin] for asin in sorted(products_by_asin)], counts


def stratified_sample(products, size, rng):
    groups = defaultdict(list)
    for product in products:
        groups[product["category"]].append(product)

    # Round quotas down, then fill remaining slots by largest fractional remainder.
    quotas = {}
    remainders = {}
    for category, group in groups.items():
        quotas[category], remainders[category] = divmod(len(group) * size, len(products))
    remaining = size - sum(quotas.values())
    for category in sorted(groups, key=lambda key: (-remainders[key], key))[:remaining]:
        quotas[category] += 1

    selected = []
    for category in sorted(groups):
        selected.extend(rng.sample(groups[category], quotas[category]))
    return sorted(selected, key=lambda product: product["product_id"])


def write_products(benchmark, sample):
    benchmark_path = DATA_DIR / "processed" / f"products_{BENCHMARK_SIZE}.parquet"
    sample_path = DATA_DIR / "sample" / f"products_{SAMPLE_SIZE}.parquet"
    outputs = [(benchmark_path, benchmark), (sample_path, sample)]

    # Finish writing both files before replacing any previous output.
    with TemporaryDirectory(prefix="preprocess-", dir=DATA_DIR) as temporary:
        staging_dir = Path(temporary)
        for path, products in outputs:
            path.parent.mkdir(parents=True, exist_ok=True)
            table = pa.Table.from_pylist(products, schema=PRODUCT_SCHEMA)
            pq.write_table(table, staging_dir / path.name)
        for path, _ in outputs:
            (staging_dir / path.name).replace(path)

    for path, products in outputs:
        camping_count = sum(CAMPING_CATEGORY in p["category_path"] for p in products)
        print(f"{path.relative_to(DATA_DIR.parent)}: {len(products):,} rows, "
              f"{camping_count:,} with {CAMPING_CATEGORY} in the source path")


def main():
    paths = sorted((DATA_DIR / "raw").glob("*.parquet"))
    if not paths:
        raise ValueError("No .parquet files found in data/raw.")

    products, counts = load_products(paths)
    print(f"Input: {len(paths)} file(s), {counts['source_rows']:,} source rows")
    print(f"Valid unique products: {len(products):,}")
    for reason, count in counts.items():
        if reason != "source_rows":
            print(f"  {reason}: {count:,}")
    if len(products) < BENCHMARK_SIZE:
        raise ValueError(f"Need at least {BENCHMARK_SIZE:,} valid products. "
                         "Add another source shard to data/raw and retry.")

    print("Most common categories among valid products:")
    for category, count in Counter(p["category"] for p in products).most_common(10):
        print(f"  {category}: {count:,}")

    stock_rng = Random(SEED)
    for product_id, product in enumerate(products, start=1):
        product["product_id"] = product_id
        product["stock"] = 0 if stock_rng.random() < 0.10 else stock_rng.randint(1, 100)

    sample_rng = Random(SEED)
    benchmark = stratified_sample(products, BENCHMARK_SIZE, sample_rng)
    sample = stratified_sample(benchmark, SAMPLE_SIZE, sample_rng)
    write_products(benchmark, sample)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(f"Preprocessing failed: {error}") from error
