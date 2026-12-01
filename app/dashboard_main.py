"""Standalone dashboard. Run app.dashboard_main:app; the catalog app is unchanged."""
from typing import Annotated

from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.dashboard_schemas import ComparisonRequest, ComparisonResponse
from app.dashboard_search import compare_search
from app.main import STATIC_DIR, app as catalog_app, get_search_service, lifespan
from app.search import SearchService


app = FastAPI(title="BOAZ Search Comparison", version="0.1.0", lifespan=lifespan)
app.exception_handlers.update(catalog_app.exception_handlers)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "dashboard.html")


@app.post("/api/search/compare", tags=["comparison"], response_model=ComparisonResponse,
          responses={503: {"description": "Database configuration or encoder unavailable"}})
def comparison(data: ComparisonRequest, service: Annotated[SearchService, Depends(get_search_service)]):
    return compare_search(service, data)


@app.get("/catalog", include_in_schema=False)
def catalog():
    return FileResponse(STATIC_DIR / "index.html")


# Reuse route handlers with this app's lifespan/state. Do not modify the original
# app's routes or files, or mount an app whose lifespan would not be started.
app.router.routes.extend(route for route in catalog_app.routes
                        if isinstance(route, APIRoute) and route.path.startswith("/api/"))
