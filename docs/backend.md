# 상품 카탈로그 개발 가이드

## 구성

FastAPI와 Pydantic이 요청 검증과 OpenAPI 문서를 담당한다. Uvicorn이 API와 정적 HTML·CSS·JavaScript를 같은 주소에서 제공한다. SQLAlchemy Core와 Psycopg 3로 PostgreSQL 쿼리와 트랜잭션을 명시하고, pgvector-python으로 384차원 벡터를 바인딩한다. Alembic은 확장과 SQL 트리거를 포함한 [DB 스키마](db_schema.md)를 빈 DB에 재현한다. 로컬 실행 명령은 [README](../README.md)에 있다.

## 상품 API

| 요청 | 성공 | 동작 |
|---|---|---|
| `POST /api/products` | `201` | 호출자가 지정한 `product_id`로 등록한다. `embedding`은 생략하거나 `null`로 보낼 수 있다. 정규화된 유한 `float32` 벡터를 제공할 때는 원소가 384개여야 한다. `Location` 헤더에 상세 경로가 들어간다. |
| `GET /api/products` | `200` | `category`, `min_price`, `max_price`, `in_stock` 조건을 AND로 결합한다. 상품 ID 오름차순으로 `items`, `limit`, `offset`, `has_more`를 반환한다. `limit`은 기본 20, 최대 100이다. `offset`의 기본값은 0이다. |
| `GET /api/products/{product_id}` | `200` | 상품 상세를 반환한다. |
| `PATCH /api/products/{product_id}` | `200` | `price`, `stock` 중 하나 이상을 수정하고 수정 후 상품을 반환한다. 실제 값이 바뀌면 변경 이력이 생성된다. |
| `DELETE /api/products/{product_id}` | `204` | 변경 이력이 없는 상품을 삭제한다. |

가격은 USD 센트 단위의 양의 정수이고, 재고는 0 이상의 정수다. 가격 필터는 양쪽 경계값을 포함한다. `in_stock=true`는 재고가 있는 상품, `false`는 품절 상품을 조회한다. 카테고리는 `category_path`를 바탕으로 계산하고 필터에서는 정확히 일치하는 값을 조회한다. 상품 응답에는 `has_embedding`과 UTC `updated_at`이 들어간다.

대상이 없으면 `404`를 반환한다. 중복 ID·Parent ASIN과 변경 이력이 있는 상품의 삭제는 `409`를 반환한다. 유효하지 않은 입력, 빈 수정 요청, 명시적 `null` 가격·재고는 `422`를 반환한다. PostgreSQL에 연결할 수 없으면 `503`을 반환한다.

Swagger UI는 `http://127.0.0.1:8000/docs`에서 열 수 있다. PowerShell에서 등록과 조회를 재현하려면 비어 있는 ID와 ASIN을 사용한다.

```powershell
$base = 'http://127.0.0.1:8000/api/products'
$product = @{
    product_id = 900000001
    parent_asin = 'BOAZ-DEMO-001'
    name = '캠핑 텐트'
    description = '2인용 텐트'
    price = 4999
    stock = 8
    category_path = @('Sports & Outdoors', 'Camping & Hiking', 'Tents')
} | ConvertTo-Json -Depth 4
Invoke-RestMethod $base -Method Post -ContentType 'application/json; charset=utf-8' -Body $product
Invoke-RestMethod "${base}?category=Tents&max_price=5000&in_stock=true"
Invoke-RestMethod "$base/900000001"
Invoke-RestMethod "$base/900000001" -Method Patch -ContentType 'application/json' -Body '{"stock":0}'
```

이 예제 상품을 수정한 뒤 `Invoke-RestMethod "$base/900000001" -Method Delete`를 실행하면 변경 이력으로 인해 `409`가 반환된다. `204` 삭제를 확인하려면 새 ID와 ASIN으로 상품을 등록하고 수정 전에 삭제한다.

## Parquet과 벡터 적재

마이그레이션을 적용한 뒤 같은 `DATABASE_URL`로 프로젝트 루트에서 실행한다. 기본 입력은 `data/sample/products_1000.parquet`과 옆의 `products_1000_embeddings` 폴더다. 벡터 폴더가 다른 위치에 있으면 `--bundle <경로>`를 사용한다.
기본 데이터가 아직 없다면 먼저 [README의 자동 설정 절차](../README.md#재생성-방법)를 실행한다. 이 절차는 데이터만 준비하며 DB 마이그레이션과 적재는 수행하지 않는다.

```powershell
uv run --locked python -m scripts.seed_products
uv run --locked python -m scripts.seed_products data/processed/products_30000.parquet
```

적재기는 Parquet SHA-256, 모델 리비전, ID 배열과 Parquet의 전체 행 순서, 벡터 타입·차원·정규화, 상품 필드와 카테고리 규칙을 검증한다. 가격은 기존 센트 값을 그대로 사용한다. 전체 적재를 단일 트랜잭션으로 처리하므로 중복 ID나 ASIN이 있으면 해당 실행의 적재 전체가 취소된다.

## 검증

다음 명령은 Docker와 DB 연결이 없는 환경에서도 실행할 수 있다. pytest는 API 계약, 필터 SQL의 파라미터 바인딩, DB 오류 코드 매핑, 소형 벡터 묶음의 적재 전 검증을 확인한다. Alembic 오프라인 명령은 DB에 접속하지 않고 DDL을 출력한다.

```powershell
uv run --locked python -m pytest -q
uv run --locked alembic upgrade head --sql
```

PostgreSQL을 준비한 뒤에는 빈 개발 DB에 마이그레이션을 적용하고 위 예제를 실행한다. 동일 가격·재고를 다시 보내도 이벤트 수가 늘지 않는지, 값을 바꾸면 `product_changes`에 이벤트 한 건과 `processed_at = NULL`이 남는지 확인한다. 변경 이력이 있는 상품의 삭제 충돌과 중복 적재 시 전체 롤백도 확인한다.
