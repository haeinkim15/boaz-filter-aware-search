# BOAZ Filter-Aware Hybrid Search

BOAZ Engineering 4인 팀의 3주 미니프로젝트다. 같은 상품과 벡터로 PostgreSQL + pgvector(B)와 PostgreSQL + Qdrant(C)의 필터 검색을 비교한다. 가격·재고·카테고리 조건의 선택도가 50%, 10%, 1%, 0.1%일 때 정확 검색 Top-10을 기준으로 Recall@10과 p95 응답 시간을 측정한다. 이후 가격·재고 변경이 검색 결과에 반영되는 시간도 비교한다.

## 상품 카탈로그 실행

Python 3.11 또는 3.12, `uv`, pgvector 0.8.7이 설치된 PostgreSQL 17을 사용한다. PowerShell에서 프로젝트 루트로 이동한 뒤 빈 개발용 데이터베이스에 연결한다. 마이그레이션을 실행하는 역할에는 테이블과 인덱스를 만들 권한이 필요하다. `vector` 확장을 만들 권한이 별도로 필요하면 DB 관리자가 해당 데이터베이스에 먼저 `CREATE EXTENSION vector`를 실행한다.

```powershell
uv sync --locked
$env:DATABASE_URL = 'postgresql+psycopg://boaz:your-password@127.0.0.1:5432/boaz'
$env:BOAZ_WRITE_TOKEN = uv run --locked python -c "import secrets; print(secrets.token_urlsafe(32))"
uv run --locked alembic upgrade head
uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 8000
```

웹 UI는 `http://127.0.0.1:8000/`, Swagger UI는 `http://127.0.0.1:8000/docs`에서 연다. 빈 DB에서도 임베딩 없이 상품을 바로 등록할 수 있다. 접속 URL 예제의 계정·암호·포트는 실제 DB 설정으로 바꾼다. 암호에 URL 예약 문자가 있으면 퍼센트 인코딩한다.

상품을 처음 등록·수정·삭제할 때 서버에 설정한 `BOAZ_WRITE_TOKEN`을 카탈로그에 입력한다. 위 명령으로 생성한 토큰을 브라우저에 붙여넣으려면 같은 PowerShell에서 `Set-Clipboard -Value $env:BOAZ_WRITE_TOKEN`을 실행한다. 토큰 없이 서버를 실행하면 조회와 검색만 가능하다. 외부에서 접속할 수 있게 배포할 때는 HTTPS를 사용하고 서버 환경변수로 토큰을 관리한다.

웹 상단 검색창에서는 Qdrant 또는 pgvector로 벡터 검색을 할 수 있다. 텍스트 검색은 `uv sync --locked --extra search`로 의존성을 설치하고 API도 `uv run --locked --extra search uvicorn app.main:app --host 127.0.0.1 --port 8000`으로 실행한다. 모델 캐시와 API 요청 예제는 [웹 벡터 검색 가이드](docs/backend.md#웹-벡터-검색)를 따른다. 상품 등록 시 임베딩 작업이 자동으로 생성되며, 아래 두 워커가 임베딩 생성과 Qdrant 반영을 처리한다. [전체 흐름과 복구 방법](docs/qdrant_sync_plan.md)을 참고한다.

```powershell
# 같은 DATABASE_URL과 HF_HUB_CACHE를 설정한 별도 터미널에서 각각 실행
uv run --locked --extra search python -m scripts.embedding_worker
uv run --locked --extra search python -m scripts.sync_qdrant
```

두 워커는 PostgreSQL 작업 테이블을 사용한다. 상품 등록은 바로 완료되고 웹의 검색 준비 상태가 `임베딩 대기 → pgvector 준비 완료 → Qdrant 준비 완료`로 바뀐다. 가격·재고 변경은 임베딩을 재생성하지 않고 payload를 갱신한다. 기존 DB도 `alembic upgrade head`가 필요하며, 마이그레이션은 기존 상품에 대해 누락된 임베딩 생성 또는 Qdrant 적재 작업을 생성한다.

Docker를 사용할 수 있는 환경에서는 기존 DB 대신 `compose.yaml`로 개발용 PostgreSQL을 시작할 수 있다. 같은 PowerShell에서 위의 `DATABASE_URL`을 이 DB에 맞춘 뒤 마이그레이션과 API를 실행한다.

```powershell
$env:POSTGRES_PASSWORD = 'your-password'
docker compose up -d --wait db
```

API 예제, 초기 적재, 검증 명령은 [백엔드 개발 가이드](docs/backend.md)에 있다. [DB 스키마](docs/db_schema.md)에서 트리거와 향후 Qdrant 매핑을 확인할 수 있다.

## B/C 적재용 데이터

처음에는 개발용 1,000건으로 적재와 검색을 확인하고, 벤치마크에는 30,000건을 사용한다. 각 데이터셋의 Parquet과 임베딩 폴더를 한 세트로 다룬다. 아래 파일은 원본을 받은 뒤 스크립트로 생성할 수 있다.

```text
data/
├── processed/
│   ├── products_30000.parquet
│   └── products_30000_embeddings/
│       ├── embeddings.npy
│       ├── product_ids.npy
│       └── embedding_metadata.json
└── sample/
    ├── products_1000.parquet
    └── products_1000_embeddings/
        ├── embeddings.npy
        ├── product_ids.npy
        └── embedding_metadata.json
```

- `embeddings.npy`는 `(상품 수, 384)` 형태의 L2 정규화된 `float32` 벡터다.
- `product_ids.npy`는 정수형(`int64`) 상품 ID 배열이다. `embeddings[i]`는 `product_ids[i]`의 벡터이며, 배열 순서는 해당 Parquet의 행 순서와 같다. 정렬이나 필터링 이후에는 `product_id`로 다시 연결한다.
- `embedding_metadata.json`에는 모델명·고정 리비전, 벡터 차원, 입력 텍스트 형식과 원본 Parquet의 SHA-256이 들어 있다. 적재 전 Parquet 체크섬과 전체 상품 ID 순서를 비교해 세트가 맞는지 확인한다.

| 담당 | 적재 및 검색 설정 |
| --- | --- |
| B · pgvector | `product_id`를 기본 키로 사용하고 `vector(384)` 열에 벡터를 적재한다. 코사인 거리 연산자 `<=>`를 사용한다. |
| C · Qdrant | `product_id`를 point ID로 쓰고 384차원 코사인 컬렉션에 적재한다. `price`, `stock`, `category`를 payload에 넣는다. |

양쪽에서 가격 필터 단위는 **USD 센트**, 재고 보유 조건은 `stock > 0`이다. 예를 들어 50달러 이하는 `price <= 5000`이다. 검색어는 메타데이터의 동일 모델 리비전으로 정규화해 한 번 인코딩하고, 같은 질의 벡터를 두 시스템에 사용한다.

## Qdrant 초기 적재와 검색 비교

1,000건 Parquet과 임베딩을 준비한 뒤, 위의 PostgreSQL 실행 절차로 빈 개발 DB에 마이그레이션을 적용한다. `$env:POSTGRES_PASSWORD`와 `$env:DATABASE_URL`을 설정한 같은 PowerShell에서 다음을 실행한다.

```powershell
docker compose up -d qdrant
Invoke-RestMethod http://127.0.0.1:6333/readyz
uv sync --locked
uv run --locked python -m scripts.seed_products
uv run --locked python -m scripts.seed_qdrant
```

`readyz`가 응답하면 적재를 시작한다. Qdrant의 기본 주소는 `http://127.0.0.1:6333`, 기본 컬렉션은 `products`다. 다른 포트는 `QDRANT_PORT`, 별도 서버 주소는 `QDRANT_URL`로 설정한다. 두 적재 명령에 동일한 Parquet 경로를 넘기면 30,000건에도 적용할 수 있다. 각 데이터셋에는 별도 컬렉션을 쓰고 적재·검색 명령에 같은 `--collection` 값을 지정한다. Qdrant 적재가 중단되면 같은 번들로 다시 실행해 남은 배치를 적재할 수 있다. 재실행 시 번들의 가격·재고가 payload에 다시 반영된다.

임베딩 생성용 `.venv-data`에서 `scripts/prepare_queries.py`로 질의 벡터를 한 번 만들거나, 팀에서 준비한 `data/queries/query_vectors.npy`를 사용한다. 실제 데이터에 있는 카테고리 값을 선택해 두 엔진의 후보 수와 정확 검색 Top-10 상품 ID 집합을 비교한다.

```powershell
.\.venv-data\Scripts\python.exe scripts\prepare_queries.py
uv run --locked python -m scripts.search_qdrant --vector-file data/queries/query_vectors.npy `
  --query-index 0 --max-price 5000 --in-stock --category 'Tents' --compare-pgvector
```

`same_eligible_count`와 `same_top_10_ids`가 `true`인지 확인한다. 정확 검색에서 10위 경계 점수가 동률이면 엔진별로 포함하는 상품 ID가 다를 수 있으므로 출력된 점수를 함께 본다. 가격 하한은 `--min-price`, 품절 필터는 `--no-in-stock`으로 지정한다. Qdrant만 조회할 때는 `--compare-pgvector`를 빼고, 후보 수도 필요하면 `--count`를 붙인다. 근사 검색은 `--mode ann --hnsw-ef 100`으로 실행한다.

`uv run --locked python -m pytest tests/test_qdrant.py -q`는 기본으로 Qdrant 인메모리 모드를 사용한다. 실행 중인 개발용 Qdrant에 `QDRANT_TEST_URL`을 지정하면 임시 컬렉션에서 payload 인덱스까지 확인한다.

## 데이터 출처와 공유

McAuley Lab의 **Amazon Reviews 2023** 중 `raw_meta_Sports_and_Outdoors` 상품 메타데이터의 첫 조각 `full-00000-of-00008.parquet`을 사용한다. 설정 스크립트가 [고정 리비전의 원본 파일](https://huggingface.co/datasets/McAuley-Lab/Amazon-Reviews-2023/resolve/100524046db2ba65a5deb76ac87af7fdd8769f11/raw_meta_Sports_and_Outdoors/full-00000-of-00008.parquet)을 내려받고 SHA-256을 확인한다. 원본은 198,428행이고, 전처리 기준을 통과한 고유 상품은 83,708건이었다. [공식 데이터셋](https://amazon-reviews-2023.github.io/) · [고정 리비전의 원본 파일 목록](https://huggingface.co/datasets/McAuley-Lab/Amazon-Reviews-2023/tree/100524046db2ba65a5deb76ac87af7fdd8769f11/raw_meta_Sports_and_Outdoors)

상품 원본과 데이터 산출물은 로컬 `data/`에 둔다. 배포자는 연구 목적을 중심으로 데이터를 공개했으며 데이터셋 사용 라이선스를 부여할 위치에 있지 않다고 밝혔다. 재배포 허용 범위를 확인하기 전에는 팀원이 공식 출처에서 직접 내려받아 재생성한다. 공유가 허용되면 접근을 제한한 팀 저장소에 같은 산출물 세트를 두고, B/C가 동일한 Parquet과 `embeddings.npy`의 SHA-256을 사용하는지 확인한다. [McAuley Lab의 라이선스 답변](https://huggingface.co/datasets/McAuley-Lab/Amazon-Reviews-2023/discussions/1)

## 상품 스키마와 전처리

| 컬럼 | Parquet 타입 | 처리 규칙 |
| --- | --- | --- |
| `product_id` | `int32` | 정제한 상품을 `parent_asin`으로 정렬하고 1부터 ID를 부여한다. |
| `parent_asin` | 문자열 | 원본 상품 식별자다. 값이 없는 행을 제외하고, 중복이면 첫 유효 행을 사용한다. |
| `name` | 문자열 | `title`의 앞뒤 공백을 제거한다. 비어 있으면 제외한다. |
| `description` | 문자열 | `description` 목록을 공백으로 합친다. 비어 있으면 `features`를 사용하며 둘 다 비어 있으면 제외한다. |
| `price` | `int32` | 유효한 양수 가격을 USD 센트 단위의 정수로 반올림한다. 예를 들어 34.99달러는 `3499`다. |
| `category` | 문자열 | `Sports & Outdoors` 아래 두 번째 분류를 쓴다. 경로가 짧으면 사용 가능한 마지막 분류를 쓴다. |
| `stock` | `int32` | 합성 재고다. 품절(`0`) 확률을 10%로 두고 나머지에 1~100개를 배정한다. |
| `category_path` | 문자열 배열 | 원본 카테고리 계층을 보관한다. 경로가 비어 있는 행은 제외한다. |

고정 시드 `42`로 재고를 만들고 카테고리별 비율에 따라 30,000건을 추출한다. 개발용 1,000건은 그 부분집합이며 같은 상품의 ID와 재고가 일치한다. 재현 시 `data/raw/`에는 위에서 지정한 첫 조각을 둔다. 스크립트가 이 폴더의 모든 Parquet을 읽으므로 조각을 추가하면 표본과 ID가 달라질 수 있다.

## 재생성 방법

Windows PowerShell에서 프로젝트 루트 기준으로 다음 명령을 실행하면 기본 데이터 준비를 자동화한다.

```powershell
python scripts\setup_sample_data.py
```

스크립트는 Python 3.11 또는 3.12를 확인하고, `.venv-data`를 생성해 데이터 의존성을 설치한다. 고정 리비전 원본을 `data/raw/`에 다운로드하고 SHA-256을 확인한 뒤, 전처리와 기본 1,000건 임베딩을 생성한다. 기존 원본 파일의 체크섬이 다르거나 불완전한 산출물이 있으면 덮어쓰지 않고 중단한다. `data/raw/`에는 지정된 원본 Parquet 하나만 두어야 한다. 모델 가중치는 첫 임베딩 실행 시 다운로드된다.

설정 스크립트는 1,000건과 30,000건의 Parquet을 모두 만들지만, 임베딩은 기본 샘플만 생성한다. 30,000건 임베딩이 필요하면 별도로 실행한다.

```powershell
.\.venv-data\Scripts\python.exe scripts\generate_embeddings.py data\processed\products_30000.parquet
```

첫 임베딩 실행에서 `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` 가중치를 다운로드한다. 상품명과 설명을 줄바꿈으로 연결해 인코딩하며 모델 입력 최대 길이는 토큰 128개다. 두 데이터셋 모두 384차원, NaN·무한대 없음, ID 중복 없음, 원본 Parquet과 ID 순서 및 체크섬 일치를 확인했다. [모델과 고정 리비전](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/tree/e8f8c211226b894fcb81acc59f3b34ba3efd5f42)



## 가격·재고 변경 시나리오 생성 및 복구

pgvector와 Qdrant의 데이터 변경 반영 성능을 비교하기 위해 동일한 상품을 대상으로 재현 가능한 가격·재고 변경 시나리오를 생성한다.

### 변경 시나리오

| 시나리오 | 변경 조건 |
|---|---|
| price_decrease | 가격 인하로 필터 조건 충족 |
| price_increase | 가격 인상으로 필터 조건 불충족 |
| out_of_stock | 재고를 0으로 변경 |
| restock | 재고를 0에서 10으로 변경 |

- 가격 필터 기준: 5,000 USD 센트
- 재고 필터 기준: stock > 0
- Random Seed: 42
- 시나리오별 최대 10개 상품 선정
- 전체 최대 40개 상품 변경
- 임베딩이 존재하는 상품만 대상으로 선정

### 실행 방법

**변경 계획 생성 (Dry run)**

`uv run --locked python -m scripts.generate_changes`

**실제 PostgreSQL 데이터 변경**

`uv run --locked python -m scripts.generate_changes --apply`

변경 전후 가격과 재고는 `data/changes/` 경로에 CSV 파일로 저장된다.

상품 변경 시 PostgreSQL 트리거를 통해 `product_changes` 테이블에 변경 이벤트가 자동으로 생성된다.

**기존 데이터 복구**

`uv run --locked python -m scripts.restore_changes <csv_path> --apply`

실제 변경을 적용했을 때 생성된 CSV 파일을 사용한다. 복구 과정에서도 변경 이벤트가 생성되며 기존 변경 이력은 유지된다.

### 검증 결과

- 상품 변경: 40/40 성공
- 변경 이벤트: 40건 생성
- CSV와 PostgreSQL 변경 데이터 일치: 40/40
- 기존 가격·재고 복구: 40/40
- 변경 및 복구 이벤트 누적: 80건
- SHA-256 비교를 통한 시나리오 재현성 확인
- 시나리오 생성 단위 테스트 5개 통과
- 전체 프로젝트 테스트 44개 통과

### 테스트 실행

`uv run --locked python -m pytest -q`

실제 DB 변경 및 복구 전에는 로컬 실험용 데이터베이스인지 확인한다. 반복 벤치마크 시 기존 변경 이벤트의 처리 상태와 데이터 초기 조건을 별도로 관리해야 한다.


## 가격·재고 변경 반영 시간 비교

PostgreSQL + pgvector 통합형 구조와 PostgreSQL + Qdrant 분리형 구조의 데이터 변경 반영 관측 시간을 비교한다.

### 실험 환경 및 방법

- 전체 상품 데이터: 1,000건
- 임베딩 차원: 384
- 변경 대상: 40개 상품
- 변경 시나리오: 가격 인하, 가격 인상, 품절, 재입고 각 10건
- 반복 횟수: 3회
- 상품별 독립적인 변경 및 복구 수행
- PostgreSQL과 Qdrant 상태 동시 관측
- 복구 후 데이터 정합성 및 동기화 완료 여부 검증

### 실험 실행

```powershell
uv run --locked python -m scripts.benchmark_sync_latency --csv $path --limit 40 --output results/sync_1000_run01.csv --apply
```

### 실험 결과

단위: ms

| Run | pgvector p50 | pgvector p95 | Qdrant p50 | Qdrant p95 |
|---|---:|---:|---:|---:|
| 01 | 3.011 | 4.237 | 1006.590 | 1049.128 |
| 02 | 3.263 | 18.917 | 1035.786 | 1187.660 |
| 03 | 2.854 | 4.291 | 1009.840 | 1072.840 |

- 각 엔진의 변경값 관측 성공: 120/120
- Timeout: 0건
- 데이터 복구 성공: 120/120
- 결과 파일: `results/sync_1000_run01.csv` ~ `sync_1000_run03.csv`

### 결과 분석

pgvector는 PostgreSQL 내부에서 상품 메타데이터와 벡터를 함께 관리하므로 별도의 DB 간 동기화 과정이 필요하지 않다.

Qdrant는 PostgreSQL 변경 이벤트를 기반으로 Worker가 데이터를 비동기적으로 동기화하기 때문에 추가적인 반영 지연이 발생한다.

본 실험의 측정값은 변경 적용 함수 반환 이후 가격·재고 변경값을 관측하기까지의 시간이며, 벡터 검색 응답 시간이나 순수 DB 처리 시간과는 구분한다.

## 웹 UI 통합 검증

상품 1,000건 기반으로 실제 웹 검색 시스템과 데이터 변경 파이프라인의 연동을 검증하였다.

| 테스트 항목 | pgvector | Qdrant |
|---|---|---|
| 한국어 의미 기반 상품 검색 | PASS | PASS |
| 가격·재고·카테고리 필터 | PASS | PASS |
| 가격 인상 후 검색 제외 | PASS | PASS |
| 가격 복구 후 검색 재포함 | PASS | PASS |
| 품절 처리 후 검색 제외 | PASS | PASS |
