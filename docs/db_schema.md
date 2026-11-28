# 상품 검색 데이터베이스 설계

## 1. 테이블 관계

| 기준 테이블 | 참조 테이블 | 관계 | 연결 컬럼 | 설명 |
|---|---|---|---|---|
| `products` | `product_changes` | 1:N | `product_changes.product_id` → `products.product_id` | 상품 한 건에 변경 이벤트가 0개 이상 연결된다. 각 이벤트는 상품 한 건을 참조한다. |

## 2. products — 상품 원본 및 검색 벡터

| 컬럼명 | 타입 | 설명 | 제약조건 및 설정 근거 |
|---|---|---|---|
| `product_id` | INT (PK) | 상품 식별자 | 양의 정수. 원본 적재 시 기존 ID 사용. [preprocess.py L158–165](../scripts/preprocess.py#L158-L165) |
| `parent_asin` | TEXT | 원본 상품 식별자 | NOT NULL, UNIQUE, 빈 문자열 제외. 공백 정리와 중복 제거. [preprocess.py L65–69](../scripts/preprocess.py#L65-L69), [L82–87](../scripts/preprocess.py#L82-L87) |
| `name` | TEXT | 상품명 | NOT NULL, 빈 문자열 제외. 원본 `title` 사용. [preprocess.py L65–69](../scripts/preprocess.py#L65-L69) |
| `description` | TEXT | 상품 설명 | NOT NULL, 빈 문자열 제외. 설명이 없으면 `features`를 사용하고 공백으로 연결한다. [preprocess.py L70–73](../scripts/preprocess.py#L70-L73), [L89](../scripts/preprocess.py#L89) |
| `price` | INT | USD 센트 단위 가격 | NOT NULL, `price > 0`. 유한한 양수 가격을 센트로 반올림하며 변환 후 0도 제외한다. [preprocess.py L42–50](../scripts/preprocess.py#L42-L50), [int32 상한](../scripts/product_rules.py#L3) |
| `stock` | INT | 합성 재고 수량 | NOT NULL, `stock >= 0`. 적재 초기값은 0 또는 1~100이며, DB에서는 양의 int32 범위까지 사용할 수 있다. [preprocess.py L158–161](../scripts/preprocess.py#L158-L161) |
| `category` | TEXT | 정확히 일치하는 조건으로 검색할 카테고리 | NOT NULL, 빈 문자열 제외. 경로에서 계산한다. [공통 카테고리 규칙](../scripts/product_rules.py#L7-L10) |
| `category_path` | TEXT[] | 원본 카테고리 경로 | NOT NULL, 빈 배열 제외. 요소 공백을 정리한다. [preprocess.py L38–39](../scripts/preprocess.py#L38-L39), [L78–81](../scripts/preprocess.py#L78-L81) |
| `embedding` | VECTOR(384) | 상품 의미 검색 벡터 | NULL 허용. 벡터를 제공하거나 초기 적재할 때는 유한한 L2 정규화 `float32` 값을 사용한다. [generate_embeddings.py L97–108](../scripts/generate_embeddings.py#L97-L108) |
| `updated_at` | TIMESTAMPTZ | 등록, 초기 적재 또는 가격·재고 변경 처리 시각 | NOT NULL, 기본값 `clock_timestamp()` |

### 데이터 규칙

- **ID.** 전체 유효 상품에 ID를 부여한 뒤 표본을 추출하므로 ID에 빈 번호가 있을 수 있다. 적재 시 원본 ID를 유지한다. [preprocess.py L158–165](../scripts/preprocess.py#L158-L165)
- **가격.** 기존 산출물의 센트 정수를 그대로 적재한다. [preprocess.py L42–50](../scripts/preprocess.py#L42-L50), [L74–77](../scripts/preprocess.py#L74-L77)
- **재고.** 고정 시드 42로 생성한 합성 데이터다. [preprocess.py L21](../scripts/preprocess.py#L21), [L158–161](../scripts/preprocess.py#L158-L161)
- **카테고리.** 경로의 첫 요소가 `Sports & Outdoors`이고 후속 요소가 있으면 첫 요소를 제거한 뒤 두 번째 요소를 사용한다. 하나뿐이면 해당 요소를 사용한다. 예를 들어 `Sports & Outdoors → Camping & Hiking → Tents`의 `category`는 `Tents`다. 카테고리 필터는 이 값과 정확히 일치하는 행을 조회한다. [공통 카테고리 규칙](../scripts/product_rules.py#L7-L10)
- **벡터.** 등록 시 임베딩 없이 저장한 상품도 조회와 일반 필터에 포함된다. 등록과 같은 트랜잭션에서 `embedding_jobs`가 생성되고 워커가 벡터를 저장한 뒤 벡터 검색에 포함된다.

### DDL

```sql
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE products (
  product_id    int         PRIMARY KEY CHECK (product_id > 0),
  parent_asin   text        NOT NULL UNIQUE CHECK (btrim(parent_asin) <> ''),
  name          text        NOT NULL CHECK (btrim(name) <> ''),
  description   text        NOT NULL CHECK (btrim(description) <> ''),
  price         int         NOT NULL CHECK (price > 0),
  stock         int         NOT NULL CHECK (stock >= 0),
  category      text        NOT NULL CHECK (btrim(category) <> ''),
  category_path text[]      NOT NULL CHECK (cardinality(category_path) > 0),
  embedding     vector(384),
  updated_at    timestamptz NOT NULL DEFAULT clock_timestamp()
);
```

문자열 CHECK는 기본적인 빈 값 방어다. API와 적재 CLI는 경로가 NULL·빈 요소 없는 1차원 목록인지 검사하고 기존 전처리 규칙으로 `category`를 계산한다. 초기 적재는 원본 카테고리도 이 계산값과 비교한다. 벡터를 저장할 때는 유한성과 정규화를 검증한다.

## 3. product_changes — 상품 변경 이벤트

가격·재고가 실제로 변경된 UPDATE를 기록한다. 상품 수정과 이벤트 저장은 같은 PostgreSQL 트랜잭션에서 처리되므로 롤백 시 함께 취소된다.

| 컬럼명 | 타입 | 설명 | 제약조건 및 설정 이유 |
|---|---|---|---|
| `change_id` | BIGINT (PK) | 변경 이벤트 식별자 | `BIGSERIAL`로 생성. 상품 ID와 달리 DB가 생성하며, 커밋 순서를 의미하지 않음 |
| `product_id` | INT (FK → products.product_id) | 변경된 상품 | NOT NULL. 상품 원본과 연결 |
| `changed_at` | TIMESTAMPTZ | 이벤트 생성 시각 | NOT NULL, 기본값 `clock_timestamp()`. 실제 커밋 시각이 아님 |
| `processed_at` | TIMESTAMPTZ | Qdrant 반영 완료를 기록한 시각 | NULL 허용. NULL은 미처리, 성공 확인 후에만 기록 |

### DDL

```sql
CREATE TABLE product_changes (
  change_id    bigserial   PRIMARY KEY,
  product_id   int         NOT NULL REFERENCES products(product_id),
  changed_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
  processed_at timestamptz
);

CREATE FUNCTION on_product_update() RETURNS trigger AS $$
BEGIN
  NEW.updated_at := clock_timestamp();
  INSERT INTO product_changes (product_id) VALUES (NEW.product_id);
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER products_on_update
BEFORE UPDATE ON products
FOR EACH ROW
WHEN (OLD.price IS DISTINCT FROM NEW.price
   OR OLD.stock IS DISTINCT FROM NEW.stock)
EXECUTE FUNCTION on_product_update();
```

### 변경 처리 범위

- 본 설계의 이벤트 대상은 가격·재고 UPDATE다. 같은 값으로 수정하면 이벤트를 생성하지 않는다.
- 등록과 삭제는 로컬 CRUD에서 제공하며 변경 이벤트는 가격·재고 UPDATE에서만 생성한다. 변경 이력을 참조하는 FK를 보존하므로 이력이 있는 상품의 삭제 요청은 `409`를 반환한다.
- `updated_at`은 등록, 초기 적재 또는 실제 가격·재고 변경 시각을 기록한다. 실험 중에는 스냅샷과 동일한 상품 및 벡터를 사용한다.

### Qdrant 동기화

- 단일 Worker가 `qdrant_sync_jobs`의 대기·선점 만료 작업을 처리한다. 상품의 현재 값과 `processed_at IS NULL`인 이벤트 ID를 한 스냅샷에서 읽고, 작업 revision이 유지된 경우에만 해당 ID를 완료 표시한다.
- 마지막 처리 ID보다 큰 이벤트만 조회하지 않는다. ID 발급 순서와 커밋 순서가 다르면 이벤트가 누락될 수 있다.
- 실패 이벤트는 미처리로 유지한다. 재시도 시 현재 상품 값을 다시 읽으며 중복 전달이 가능하다. 이 방식은 최신 상태의 일치를 목표로 하고 중간 변경값의 전달을 보장하지 않는다.
- Qdrant 요청 접수만으로 완료 처리하지 않는다. 반영 완료를 확인하며, point 누락과 부분 실패는 성공으로 간주하지 않는다.

## 4. 인덱스

| 인덱스명 | 대상 | 방식 | 목적 및 설정 근거 |
|---|---|---|---|
| `products_category_idx` | `products.category` | B-tree | 카테고리 완전 일치 필터 |
| `products_price_idx` | `products.price` | B-tree | 가격 범위 필터 |
| `products_stock_idx` | `products.stock` | B-tree | 재고 조건 필터 |
| `products_embedding_idx` | `products.embedding` | HNSW, `vector_cosine_ops` | 코사인 벡터 검색. 초기 실험 설정 `m=16`, `ef_construction=64` |
| `product_changes_pending_idx` | `product_changes.change_id` | 부분 B-tree | `processed_at IS NULL`인 이벤트 조회 |

```sql
CREATE INDEX products_category_idx ON products (category);
CREATE INDEX products_price_idx ON products (price);
CREATE INDEX products_stock_idx ON products (stock);
CREATE INDEX products_embedding_idx ON products
  USING hnsw (embedding vector_cosine_ops)
  WITH (m = 16, ef_construction = 64);
CREATE INDEX product_changes_pending_idx ON product_changes (change_id)
  WHERE processed_at IS NULL;
```

인덱스는 초기 설계다. 필터 인덱스와 HNSW가 항상 함께 사용된다고 가정하지 않으며 실제 실행 계획으로 확인한다. 튜닝한 설정은 벤치마크 결과에 기록한다.

## 5. Qdrant 매핑

| PostgreSQL | Qdrant | 규칙 |
|---|---|---|
| `products.product_id` | `products` 컬렉션의 point ID | A의 상품 ID 유지 |
| `products.embedding` | vector | 유효한 벡터가 있는 상품을 대상으로 size `384`, distance `Cosine`, 동일 임베딩 사용 |
| `products.price` | payload `price` | integer, payload 인덱스 `integer` |
| `products.stock` | payload `stock` | integer, payload 인덱스 `integer` |
| `products.category` | payload `category` | keyword, payload 인덱스 `keyword` |

| 필터 | PostgreSQL | Qdrant |
|---|---|---|
| 50달러 이하 | `price <= 5000` | `price` range `lte: 5000` |
| 재고 있음 | `stock > 0` | `stock` range `gt: 0` |
| 지정 카테고리 | `category = :category` | `category` match `value: <동일한 문자열>` |

복합 조건은 AND로 결합하고, 생략한 조건은 제한하지 않는다. 카테고리 값과 조건 충족 건수는 실제 적재 데이터에서 확인한다. `:category`는 설명용 표기이며 실제 SQL은 드라이버의 파라미터 바인딩을 사용한다.

## 6. PostgreSQL 작업 큐

`0002_search_workers` 마이그레이션이 아래 테이블과 `products_queue_search_work` AFTER 트리거를 추가한다. `product_changes`는 기존 가격·재고 감사 이력의 의미와 삭제 FK 제약을 유지한다.

| 테이블 | 키 / 추가 필드 | 역할 |
|---|---|---|
| `embedding_jobs` | `product_id` PK, `products` FK `ON DELETE CASCADE`, `model_revision` | 임베딩 없는 상품의 모델 처리 작업. 상품 삭제 시 취소된다. |
| `qdrant_sync_jobs` | `product_id` PK, `revision`, `operation` (`upsert` / `payload` / `delete`) | 상품별 최신 반영 요청. 삭제 후에도 작업을 유지하므로 상품 FK가 없다. |

두 테이블의 공통 필드는 `status` (`pending` / `running` / `done` / `failed`), `attempts`, `run_after`, `locked_until`, `lock_token`, `last_error`, `updated_at`이다. 대기·처리 중 작업의 `(run_after, product_id)` 부분 인덱스가 있다. `FOR UPDATE SKIP LOCKED`로 짧게 선점한 뒤 추론·네트워크 요청은 트랜잭션 밖에서 수행한다. 완료·실패 기록에는 소유 토큰과 유효한 선점 시간을 확인한다.

상품 INSERT에서 임베딩이 없으면 임베딩 작업을, 있으면 Qdrant upsert 작업을 생성한다. 임베딩 완료 UPDATE는 Qdrant upsert를 생성하며 가격·재고·카테고리 변경은 payload 작업을 생성한다. 미완료 upsert가 있으면 payload 변경으로 축소하지 않는다. 삭제는 기존 감사 이력 FK가 허용하는 경우에만 수행되고, 임베딩 작업을 취소하면서 Qdrant delete 작업을 남긴다. 동일 상품의 새 요청은 revision을 증가시키고 대기 상태로 합쳐진다.

기존 상품도 마이그레이션 시 같은 규칙으로 backfill한다. 자세한 트랜잭션 흐름과 복구 절차는 [워커 가이드](qdrant_sync_plan.md)를 따른다.
