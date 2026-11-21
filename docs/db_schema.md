# 상품 검색 데이터베이스 설계

## 1. 테이블 관계

| 기준 테이블 | 참조 테이블 | 관계 | 연결 컬럼 | 설명 |
|---|---|---|---|---|
| `products` | `product_changes` | 1:N | `product_changes.product_id` → `products.product_id` | 상품 한 건에 변경 이벤트가 0개 이상 연결된다. 각 이벤트는 상품 한 건을 참조한다. |

## 2. products — 상품 원본 및 검색 벡터

| 컬럼명 | 타입 | 설명 | 제약조건 및 설정 근거 |
|---|---|---|---|
| `product_id` | INT (PK) | 상품 식별자 | [preprocess.py L159–166](../scripts/preprocess.py#L159-L166) |
| `parent_asin` | TEXT | 원본 상품 식별자 | NOT NULL, UNIQUE, 빈 문자열 제외. 공백 정리 및 중복 제거: [preprocess.py L62–66](../scripts/preprocess.py#L62-L66), [L79–88](../scripts/preprocess.py#L79-L88) |
| `name` | TEXT | 상품명 | NOT NULL, 빈 문자열 제외. 원본 `title` 사용: [preprocess.py L63–66](../scripts/preprocess.py#L63-L66), [L89](../scripts/preprocess.py#L89) |
| `description` | TEXT | 상품 설명 | NOT NULL, 빈 문자열 제외. 설명이 없으면 `features` 사용 후 공백으로 연결: [preprocess.py L67–70](../scripts/preprocess.py#L67-L70), [L90](../scripts/preprocess.py#L90) |
| `price` | INT | USD 센트 단위 가격 | NOT NULL, `price > 0`. 유한한 양수 가격을 센트로 반올림하며 변환 후 0도 제외: [preprocess.py L39–47](../scripts/preprocess.py#L39-L47). int32 상한: [L17](../scripts/preprocess.py#L17) |
| `stock` | INT | 합성 재고 수량 | NOT NULL, `stock >= 0`. 초기 값은 0 또는 1~100. 100은 DB 상한이 아님: [preprocess.py L159–162](../scripts/preprocess.py#L159-L162) |
| `category` | TEXT | 완전 일치 검색에 사용하는 카테고리 | NOT NULL, 빈 문자열 제외. 경로에서 분류 추출: [preprocess.py L83–93](../scripts/preprocess.py#L83-L93) |
| `category_path` | TEXT[] | 원본 카테고리 경로 | NOT NULL, 빈 배열 제외. 요소 공백 정리 및 빈 경로 제외: [preprocess.py L35–36](../scripts/preprocess.py#L35-L36), [L75–78](../scripts/preprocess.py#L75-L78) |
| `embedding` | VECTOR(384) | 상품 의미 검색 벡터 | NOT NULL. float32, L2 정규화. [generate_embeddings.py L17–20](../scripts/generate_embeddings.py#L17-L20), [L97–108](../scripts/generate_embeddings.py#L97-L108) |
| `updated_at` | TIMESTAMPTZ | 초기 적재 또는 가격·재고 변경 처리 시각 | NOT NULL, 기본값 `clock_timestamp()` |

### 데이터 규칙

- **ID:** 전체 유효 상품에 ID를 부여한 뒤 표본을 추출하므로 ID에 빈 번호가 있을 수 있다. 적재 시 재번호를 부여하지 않는다. [preprocess.py L96](../scripts/preprocess.py#L96), [L159–166](../scripts/preprocess.py#L159-L166)
- **가격:** A가 이미 센트 정수로 변환했으므로 적재 시 다시 100을 곱하지 않는다. 가격 누락을 0으로 대체하지 않는다. [preprocess.py L39–47](../scripts/preprocess.py#L39-L47), [L71–74](../scripts/preprocess.py#L71-L74)
- **재고:** 실제 판매 재고가 아닌 고정 시드 42의 합성 데이터다. [preprocess.py L16](../scripts/preprocess.py#L16), [L159–162](../scripts/preprocess.py#L159-L162)
- **카테고리:** 경로의 첫 요소가 `Sports & Outdoors`이고 후속 요소가 있으면 첫 요소를 제거한 뒤 두 번째 요소를 사용한다. 하나뿐이면 해당 요소를 사용한다. 예를 들어 `Sports & Outdoors → Camping & Hiking → Tents`의 `category`는 `Tents`다. [preprocess.py L18](../scripts/preprocess.py#L18), [L83–93](../scripts/preprocess.py#L83-L93)
- **카테고리 검색:** `category = 'Camping & Hiking'`은 캠핑 하위 상품 전체 검색이 아니다. [preprocess.py L134–137](../scripts/preprocess.py#L134-L137)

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
  embedding     vector(384) NOT NULL,
  updated_at    timestamptz NOT NULL DEFAULT clock_timestamp()
);
```

문자열 CHECK는 기본적인 빈 값 방어다. 적재 단계에서는 Python 전처리와 동일한 공백 규칙, 경로가 NULL·빈 요소 없는 1차원 목록인지, `category`가 경로에서 계산한 값과 일치하는지도 검사한다. 벡터의 유한성·정규화는 적재 단계에서 검증한다.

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
END $$ LANGUAGE plpgsql;

CREATE TRIGGER products_on_update
BEFORE UPDATE ON products
FOR EACH ROW
WHEN (OLD.price IS DISTINCT FROM NEW.price
   OR OLD.stock IS DISTINCT FROM NEW.stock)
EXECUTE FUNCTION on_product_update();
```

### 변경 처리 범위

- 본 설계의 이벤트 대상은 가격·재고 UPDATE다. 같은 값으로 수정하면 이벤트를 생성하지 않는다.
- 초기 INSERT는 이벤트를 생성하지 않는다. 초기 적재 이후 INSERT/DELETE와 ID·카테고리·경로·텍스트·벡터 변경은 본 설계의 동기화 대상이 아니다.
- 범위 밖 변경을 DDL이 모두 차단하는 것은 아니다. 해당 변경은 실험에서 수행하지 않는다. `updated_at`도 모든 컬럼의 일반적인 최종 수정 시각으로 해석하지 않는다.
- 단일 Worker가 배치를 순차 처리하며 `processed_at IS NULL`인 이벤트를 읽는다. 상품의 현재 값을 반영하고, 성공한 상품에 대응하는 이번 배치의 이벤트 ID만 완료 표시한다.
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
| `products.embedding` | vector | size `384`, distance `Cosine`, 동일 임베딩 사용 |
| `products.price` | payload `price` | integer, payload 인덱스 `integer` |
| `products.stock` | payload `stock` | integer, payload 인덱스 `integer` |
| `products.category` | payload `category` | keyword, payload 인덱스 `keyword` |

| 필터 | PostgreSQL | Qdrant |
|---|---|---|
| 50달러 이하 | `price <= 5000` | `price` range `lte: 5000` |
| 재고 있음 | `stock > 0` | `stock` range `gt: 0` |
| 지정 카테고리 | `category = :category` | `category` match `value: <동일한 문자열>` |

복합 조건은 AND로 결합하고, 생략한 조건은 제한하지 않는다. 카테고리 값과 조건 충족 건수는 실제 적재 데이터에서 확인한다. `:category`는 설명용 표기이며 실제 SQL은 드라이버의 파라미터 바인딩을 사용한다.
