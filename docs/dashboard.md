# 검색 성능 비교 화면

기존 FastAPI 앱의 첫 화면을 검색 비교 대시보드로 제공한다. 기존 상품 CRUD, 검색 서비스, 인코더와 pgvector·Qdrant 검색 구현을 재사용한다. 상품 카탈로그는 `/catalog`에 있고, 비교 결과의 상품명을 누르면 기존 상품 상세 대화상자가 열린다.

## 실행

기존 README의 DB 실행·마이그레이션·데이터 적재 절차를 따른다. API는 같은 진입점으로 실행한다.

```powershell
uv run --locked --extra search uvicorn app.main:app --host 127.0.0.1 --port 8003
```

`DATABASE_URL`, `QDRANT_URL`, `QDRANT_COLLECTION`은 기존 앱과 동일하다. `.env` 파일은 앱이 자동으로 읽지 않으므로 실행하는 PowerShell의 환경변수로 설정한다. 첫 텍스트 요청에서는 고정 리비전의 모델 로딩에 시간이 걸릴 수 있다.

## 비교 API

`POST /api/search/compare`는 기존 검색 요청에서 `engine`만 제외한 필드를 받는다. `query`와 `vector` 중 하나를 지정한다. 화면의 가격은 USD이며 요청할 때 정수 센트로 바꾼다.

- 검색어는 한 번만 인코딩하고, 동일한 벡터와 필터를 두 엔진에 전달한다.
- 기존 `SearchService.search`를 순차 호출하며 먼저 호출하는 엔진은 무작위로 정한다.
- 한쪽 엔진이 실패하면 `results`의 해당 항목에 `error`를 기록하고 다른 쪽 결과를 보존한다. 모델 준비 실패는 `503`이다.
- `encode_ms`는 공통 인코딩 시간이다. 카드의 `search_ms`는 기존 서비스의 엔진 요청 관측 시간으로 연결 준비 등이 포함될 수 있다. 상품 정보 조회는 `total_ms`에 포함된다.
- 이 응답은 한 번의 관측값이다. 정확도 기준이나 반복 벤치마크를 대신하지 않는다.
- 검색 결과는 상품 ID로 합치고, 각 엔진의 순위와 유사도를 각각 표시한다. 한쪽 결과에 없는 값은 `—`다.

기존 `POST /api/search` 요청·응답과 상품 API는 유지한다.

## 저장된 벤치마크

`GET /api/benchmarks`는 완료된 실행 목록, `GET /api/benchmarks/{run_id}`는 해당 실행의 검증된 요약값을 반환한다. 기본 경로는 `data/dashboard-benchmarks/runs/<run_id>/`이며 `DASHBOARD_BENCHMARK_DIR`로 상위 디렉터리를 바꿀 수 있다.

기존 `scripts.benchmark_search`가 만든 `run.json`과 `summary.json`을 사용한다. 두 엔진의 측정 조건이 일치하고 실행 상태가 `completed`인 결과만 표시한다. 실행 중이거나 실패한 파일은 목록에 넣지 않는다. 그래프는 `search_p95_ms`와 `recall_at_10`을 사용하고, 모드별로 목표 선택도 50%, 10%, 1%, 0.1%를 비교한다. 실제 선택도와 수치는 ‘측정값과 실험 정보’에서 확인한다. 빈 Recall은 0으로 바꾸지 않는다.

검색 조건을 바꿔도 저장된 벤치마크의 조건은 변하지 않는다. 저장 결과가 없으면 가짜 그래프 대신 ‘측정 결과 없음’을 표시한다. 데이터 산출물은 기존 `.gitignore` 정책에 따라 로컬에만 보관한다.

## 분리된 샘플 실험 실행

다음 명령은 기존 적재·검색·정답 생성·스냅샷 검증·측정 도구를 조합한다. `DATABASE_URL`의 서버에 새 DB를 만들 권한이 필요하며, 실행 중인 Qdrant와 기존 1,000개 샘플 번들·질의 벡터가 있어야 한다.

```powershell
$revision = git rev-parse HEAD
uv run --locked --extra search python -m scripts.run_dashboard_benchmark --repeats 5 --source-revision $revision
```

기본 실험 DB는 `boaz_dashboard_benchmark`, 컬렉션은 `dashboard_benchmark_1000`이다. 기존 카탈로그와 같은 DB·컬렉션 이름은 거부하며, 기존 DB를 삭제하거나 비우지 않는다. 임시 API는 `127.0.0.1:8013`에서 실행되고 측정 후 종료한다. 작업 중에는 전용 실험 DB·컬렉션을 수정하거나 워커를 연결하지 않는다. 실험 후 대시보드를 새로고침하면 결과가 나타난다.

기존 도구가 워밍업, 네 가지 엔진·모드 조합, 무작위 실행 순서, float64 코사인 정답 기준 Recall, p50·p95 계산을 담당한다. 시작 전과 종료 후 양쪽 저장소의 ID·가격·재고·카테고리·벡터를 검증한다. 종료 후 검증 실패 시 결과를 무효화한다.

1,000개 샘플의 단일 클라이언트 실험은 개발 검증용이며 30,000개 데이터나 동시 부하 실험의 결과를 대체하지 않는다. 다른 프로세스의 CPU·I/O 사용도 측정값에 영향을 줄 수 있다.

## 검증

```powershell
uv run --locked python -m pytest -q
```

기존 워커 통합 테스트는 기존 가이드대로 `PGVECTOR_TEST_URL`, `QDRANT_TEST_URL`을 지정한다. 새 테스트는 공통 벡터·필터 전달, 부분 실패 보존, API 검증, 완료된 벤치마크 노출과 잘못된 결과 제외를 확인한다.
