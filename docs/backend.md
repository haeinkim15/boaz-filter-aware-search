# 상품 카탈로그 개발 가이드

## 구성

FastAPI와 Pydantic이 요청 검증과 OpenAPI 문서를 담당한다. Uvicorn이 API와 정적 HTML·CSS·JavaScript를 같은 주소에서 제공한다. SQLAlchemy Core와 Psycopg 3로 PostgreSQL 쿼리와 트랜잭션을 명시하고, pgvector-python으로 384차원 벡터를 바인딩한다. Alembic은 확장과 SQL 트리거를 포함한 [DB 스키마](db_schema.md)를 빈 DB에 재현한다. 로컬 실행 명령은 [README](../README.md)에 있다.

## 상품 API

| 요청 | 성공 | 동작 |
|---|---|---|
| `POST /api/products` | `201` | 호출자가 지정한 `product_id`로 등록한다. `embedding` 생략·`null`이면 임베딩 생성 작업을 상품과 같은 트랜잭션에서 등록한다. 벡터를 직접 제공하면 생성 단계를 건너뛰고 Qdrant 반영 작업을 등록한다. 벡터는 유한하고 정규화된 384차원 float32여야 한다. `Location` 헤더에 상세 경로가 들어간다. |
| `GET /api/products` | `200` | `category`, `min_price`, `max_price`, `in_stock` 조건을 AND로 결합한다. 상품 ID 오름차순으로 `items`, `limit`, `offset`, `has_more`를 반환한다. `limit`은 기본 20, 최대 100이다. `offset`의 기본값은 0이다. |
| `GET /api/products/{product_id}` | `200` | 상품 상세를 반환한다. |
| `PATCH /api/products/{product_id}` | `200` | `price`, `stock` 중 하나 이상을 수정하고 수정 후 상품을 반환한다. 실제 값이 바뀌면 변경 이력이 생성된다. |
| `DELETE /api/products/{product_id}` | `204` | 변경 이력이 없는 상품을 삭제한다. |

가격은 USD 센트 단위의 양의 정수이고, 재고는 0 이상의 정수다. 가격 필터는 양쪽 경계값을 포함한다. `in_stock=true`는 재고가 있는 상품, `false`는 품절 상품을 조회한다. 카테고리는 `category_path`를 바탕으로 계산하고 필터에서는 정확히 일치하는 값을 조회한다. 상품 응답에는 `has_embedding`, UTC `updated_at`, `embedding_status`, `qdrant_status`가 들어간다. 두 상태는 각각 `pending`, `running`, `ready`, `failed`이며 Qdrant에는 `waiting_embedding`도 있다. 웹은 대기·처리 중인 상품의 상태를 3초마다 갱신한다.

대상이 없으면 `404`를 반환한다. 중복 ID·Parent ASIN과 변경 이력이 있는 상품의 삭제는 `409`를 반환한다. 유효하지 않은 입력, 빈 수정 요청, 명시적 `null` 가격·재고는 `422`를 반환한다. PostgreSQL에 연결할 수 없으면 `503`을 반환한다.

Swagger UI는 `http://127.0.0.1:8000/docs`에서 열 수 있다. PowerShell에서 등록과 조회를 재현하려면 비어 있는 ID와 ASIN을 사용한다.

상품 등록·수정·삭제에는 `Authorization: Bearer <token>` 헤더가 필요하다. Swagger UI에서는 `Authorize`에 서버와 동일한 `BOAZ_WRITE_TOKEN`을 입력한다. 서버에 토큰이 설정되지 않으면 변경 요청은 `403`, 토큰이 누락되거나 잘못되면 `401`을 반환한다.

```powershell
$base = 'http://127.0.0.1:8000/api/products'
$headers = @{ Authorization = "Bearer $env:BOAZ_WRITE_TOKEN" }
$product = @{
    product_id = 900000001
    parent_asin = 'BOAZ-DEMO-001'
    name = '캠핑 텐트'
    description = '2인용 텐트'
    price = 4999
    stock = 8
    category_path = @('Sports & Outdoors', 'Camping & Hiking', 'Tents')
} | ConvertTo-Json -Depth 4
Invoke-RestMethod $base -Method Post -Headers $headers -ContentType 'application/json; charset=utf-8' -Body $product
Invoke-RestMethod "${base}?category=Tents&max_price=5000&in_stock=true"
Invoke-RestMethod "$base/900000001"
Invoke-RestMethod "$base/900000001" -Method Patch -Headers $headers -ContentType 'application/json' -Body '{"stock":0}'
```

이 예제 상품을 수정한 뒤 `Invoke-RestMethod "$base/900000001" -Method Delete -Headers $headers`를 실행하면 변경 이력으로 인해 `409`가 반환된다. `204` 삭제를 확인하려면 새 ID와 ASIN으로 상품을 등록하고 수정 전에 삭제한다.

## 웹 벡터 검색

`POST /api/search`는 텍스트 또는 미리 만든 질의 벡터로 Qdrant와 pgvector를 조회한다. 웹에서는 상단 검색어를 입력하고 엔진, 정확/근사 모드, 결과 수를 선택한다. 가격·재고·카테고리 조건을 함께 적용하며, 검색어를 비우거나 초기화하면 일반 목록으로 돌아간다. 결과는 유사도순으로 표시하며 상품 상세와 가격·재고 수정 기능도 그대로 사용할 수 있다.

텍스트 검색은 API 가상환경에 선택 의존성을 설치해야 한다. 기존 데이터 생성 환경의 모델 캐시를 지정하면 같은 고정 리비전의 가중치를 재사용할 수 있다. 다음 환경변수를 설정한 같은 PowerShell에서 API를 실행한다. `DATABASE_URL`과 데이터 적재는 기존 절차를 따른다.

```powershell
uv sync --locked --extra search
$env:HF_HUB_CACHE = Join-Path (Get-Location) '.venv-data\huggingface\hub'
$env:QDRANT_URL = 'http://127.0.0.1:6333'
$env:QDRANT_COLLECTION = 'products'
uv run --locked --extra search uvicorn app.main:app --host 127.0.0.1 --port 8000
```

모델은 첫 텍스트 요청에서 불러와 프로세스 안에서 재사용한다. 같은 모델에 대한 인코딩은 순차 실행하며 기존 인코더의 최대 128개 질의 캐시를 재사용한다. 최초 실행에서 캐시가 없으면 가중치를 다운로드하므로 응답 시간이 길어질 수 있다. 상품과 질의는 같은 모델 리비전, 384차원, L2 정규화를 사용한다.

```powershell
$body = @{
    query = '가벼운 캠핑 의자'
    engine = 'qdrant'
    mode = 'exact'
    k = 10
    max_price = 5000
    in_stock = $true
} | ConvertTo-Json
Invoke-RestMethod 'http://127.0.0.1:8000/api/search' -Method Post `
    -ContentType 'application/json; charset=utf-8' -Body $body
```

| 필드 | 규칙 |
|---|---|
| `query` / `vector` | 둘 중 하나만 제공한다. `query`는 공백 제거 후 1~1,000자다. `vector`는 기존 임베딩과 같은 384차원 정규화 배열이며 텍스트 모델 없이 사용할 수 있다. |
| `engine` | `qdrant`(기본값) 또는 `pgvector`. Qdrant 결과의 상품 정보도 PostgreSQL에서 조회하므로 DB 연결이 필요하다. |
| `mode` | `exact`(기본값) 또는 `ann`. 기존 CLI와 같은 검색 구현을 사용한다. |
| `k` / `ef_search` | 결과 수는 기본 10, 최대 100이다. 탐색 범위는 기본 100, 1~1,000이며 근사 검색에서 사용한다. |
| 필터 | `category`, `min_price`, `max_price`, `in_stock`을 AND로 적용한다. 가격은 USD 센트이며 경계값을 포함한다. |

응답의 `items`는 상품 필드에 `score`(코사인 유사도)와 `distance`를 추가하며 벡터 자체는 반환하지 않는다. 유사도가 클수록 비슷한 상품이다. `timings`는 `encode_ms`, `search_ms`, `total_ms`를 밀리초로 반환한다. 첫 모델 로딩은 인코딩 시간에 포함되며 전체 시간에는 상품 정보 조회도 포함된다. 웹 요청의 처리 시간으로, 통제된 벤치마크 결과와 구별한다.

Qdrant 필터는 적재된 payload를 기준으로 적용하고 상품 정보는 현재 PostgreSQL 값을 반환한다. 비동기 동기화가 완료되기 전에는 가격·재고 수정 후 두 값이 다를 수 있다. DB에서 사라진 상품은 결과에서 제외하고 `unavailable_count`로 알린다. 후보가 부족하면 요청한 `k`보다 적게 반환한다. 자동으로 다른 엔진으로 전환하지 않는다.

잘못된 입력은 `422`, DB·Qdrant 연결 또는 텍스트 모델 준비 실패는 원인 안내와 함께 `503`을 반환한다. 상품 임베딩 생성과 Qdrant 반영은 API와 별도로 실행하는 [두 워커](qdrant_sync_plan.md)가 처리한다.

## 임베딩·동기화 워커 실행

`uv sync --locked --extra search`와 `uv run --locked --extra search alembic upgrade head`를 먼저 실행한다. API와 동일한 `DATABASE_URL`, `QDRANT_URL`, `QDRANT_COLLECTION`을 설정한다. 임베딩 워커에는 위의 `HF_HUB_CACHE`도 설정한다. 다음 명령은 별도 터미널에서 각각 실행한다.

```powershell
uv run --locked --extra search python -m scripts.embedding_worker
uv run --locked --extra search python -m scripts.sync_qdrant
```

`--once`는 최대 한 배치(기본 32개)를 처리하고 종료한다. `--batch-size`, `--poll-interval`, `--lease-seconds`, `--max-attempts`, `--retry-seconds`로 동작을 조절한다. 기본 선점 시간은 300초, 최대 시도는 5회이며 실패 재시도는 1초부터 최대 60초까지 늘어난다. 최초 모델 로딩과 추론 시간이 선점 시간보다 길면 `--lease-seconds`를 늘린다. 종료 신호를 받으면 현재 작업을 마친 후 종료하고, 강제 종료된 작업은 선점 만료 후 회수한다. 단일 `--once` 실행에서 실패·재시도가 발생하면 종료 코드는 1이다.

실패 원인은 해당 작업 테이블의 `last_error`에서 확인한다. 원인을 고친 뒤 `--retry-failed`로 실패 작업을 다시 대기 상태로 바꿀 수 있다. Qdrant payload 갱신 대상의 point가 누락된 경우 초기 적재나 해당 point 복구를 먼저 수행한다.

```powershell
uv run --locked --extra search python -m scripts.embedding_worker --retry-failed --once
uv run --locked --extra search python -m scripts.sync_qdrant --retry-failed --once
```

일반 테스트는 외부 서비스 없이 실행할 수 있다. `PGVECTOR_TEST_URL`을 개발용 PostgreSQL URL로 설정하면 `tests/test_workers.py`가 임시 스키마에서 전체 파이프라인과 장애 복구를 검증한다. `QDRANT_TEST_URL`도 설정하면 임시 Qdrant 컬렉션을 사용하며, 생략하면 Qdrant 인메모리 모드를 사용한다.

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
