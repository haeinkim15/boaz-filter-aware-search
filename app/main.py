from contextlib import asynccontextmanager
from hmac import compare_digest
from os import environ
from pathlib import Path
from re import fullmatch
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import AfterValidator
from sqlalchemy.exc import OperationalError

from app.db import database_url, open_engine
from app.products import ProductConflict, ProductRepository
from app.schemas import ProductCreate, ProductFilters, ProductID, ProductPage, ProductPatch, ProductRead, require_update
from app.schemas import VectorSearchRequest, VectorSearchResponse
from app.search import SearchService, SearchUnavailable
from app.dashboard_schemas import ComparisonRequest, ComparisonResponse
from app.dashboard_search import compare_search

STATIC_DIR = Path(__file__).with_name("static")
write_bearer = HTTPBearer(auto_error=False, scheme_name="ProductWriteToken")


@asynccontextmanager
async def lifespan(app: FastAPI):
    token = environ.get("BOAZ_WRITE_TOKEN", "")
    if token and not fullmatch(r"[A-Za-z0-9_-]{32,}", token):
        raise ValueError("BOAZ_WRITE_TOKEN must be a URL-safe token of at least 32 characters.")
    app.state.write_token = token.encode("ascii")
    url = database_url()
    engine = open_engine(url) if url else None
    app.state.engine = engine
    app.state.search = SearchService(engine)
    try:
        yield
    finally:
        app.state.search.close()
        if engine is not None:
            engine.dispose()


app = FastAPI(title="BOAZ Product Catalog", version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "dashboard.html")


@app.get("/catalog", include_in_schema=False)
def catalog():
    return FileResponse(STATIC_DIR / "index.html")


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, error: RequestValidationError):
    # Echoing raw input can make invalid non-finite numbers fail JSON serialization.
    details = [{key: item[key] for key in ("loc", "msg", "type")} for item in error.errors()]
    return JSONResponse(status_code=422, content={"detail": details})


@app.exception_handler(OperationalError)
async def unavailable_database(_request: Request, _error: OperationalError):
    return JSONResponse(status_code=503, content={"detail": "PostgreSQL is unavailable."})


@app.exception_handler(ProductConflict)
async def conflicting_product(_request: Request, error: ProductConflict):
    return JSONResponse(status_code=409, content={"detail": str(error)})


@app.exception_handler(SearchUnavailable)
async def unavailable_search(_request: Request, error: SearchUnavailable):
    return JSONResponse(status_code=503, content={"detail": str(error)})


def get_search_service(request: Request) -> SearchService:
    if request.app.state.engine is None:
        raise HTTPException(status_code=503, detail="Set DATABASE_URL to connect to PostgreSQL.")
    return request.app.state.search


@app.post("/api/search", tags=["search"], responses={503: {"description": "Search engine or encoder unavailable"}})
def search_products(
    data: VectorSearchRequest, service: Annotated[SearchService, Depends(get_search_service)],
) -> VectorSearchResponse:
    return service.search(data)


@app.post("/api/search/compare", tags=["search"], response_model=ComparisonResponse,
          responses={503: {"description": "Database configuration or encoder unavailable"}})
def comparison(data: ComparisonRequest, service: Annotated[SearchService, Depends(get_search_service)]):
    return compare_search(service, data)


def get_repository(request: Request) -> ProductRepository:
    engine = request.app.state.engine
    if engine is None:
        raise HTTPException(status_code=503, detail="Set DATABASE_URL to connect to PostgreSQL.")
    return ProductRepository(engine)


Repository = Annotated[ProductRepository, Depends(get_repository)]


def require_product_write_token(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(write_bearer)],
) -> None:
    token = request.app.state.write_token
    if not token:
        raise HTTPException(status_code=403, detail="상품 변경이 비활성화되어 있습니다. 서버에 BOAZ_WRITE_TOKEN을 설정하세요.")
    if credentials is None or not compare_digest(token, credentials.credentials.encode("utf-8")):
        raise HTTPException(
            status_code=401,
            detail="상품 변경 토큰이 없거나 올바르지 않습니다.",
            headers={"WWW-Authenticate": "Bearer"},
        )


@app.get("/api/categories", tags=["categories"])
def list_categories(repo: Repository) -> list[list[str]]:
    return repo.list_category_paths()

@app.get("/api/categories/filters", tags=["categories"])
def list_filter_categories(repo: Repository) -> list[str]:
    return repo.list_categories()

router = APIRouter(
    prefix="/api/products",
    tags=["products"],
    responses={503: {"description": "PostgreSQL is unavailable"}},
)


@router.post(
    "", status_code=201, dependencies=[Depends(require_product_write_token)],
    responses={409: {"description": "Duplicate product ID or parent ASIN"}},
)
def create_product(data: ProductCreate, repo: Repository, response: Response) -> ProductRead:
    product = repo.create(data)
    response.headers["Location"] = f"/api/products/{product.product_id}"
    return product


@router.get("")
def list_products(filters: Annotated[ProductFilters, Query()], repo: Repository) -> ProductPage:
    return repo.list(filters)


@router.get("/{product_id}", responses={404: {"description": "Product not found"}})
def get_product(product_id: ProductID, repo: Repository) -> ProductRead:
    product = repo.get(product_id)
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found.")
    return product


@router.patch(
    "/{product_id}", dependencies=[Depends(require_product_write_token)],
    responses={404: {"description": "Product not found"}},
)
def update_product(
    product_id: ProductID, changes: Annotated[ProductPatch, AfterValidator(require_update)], repo: Repository
) -> ProductRead:
    product = repo.update(product_id, changes)
    if product is None:
        raise HTTPException(status_code=404, detail="Product not found.")
    return product


@router.delete(
    "/{product_id}",
    status_code=204,
    dependencies=[Depends(require_product_write_token)],
    responses={404: {"description": "Product not found"}, 409: {"description": "Product has change history"}},
)
def delete_product(product_id: ProductID, repo: Repository) -> Response:
    if not repo.delete(product_id):
        raise HTTPException(status_code=404, detail="Product not found.")
    return Response(status_code=204)


app.include_router(router)
