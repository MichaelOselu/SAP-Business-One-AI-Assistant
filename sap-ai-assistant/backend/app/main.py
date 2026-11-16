import asyncio
import logging
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.agents.orchestrator import Orchestrator
from app.api.ai import router as ai_router
from app.api.analytics import router as analytics_router
from app.api.auth import current_user, router as auth_router
from app.api.explorer import router as explorer_router
from app.api.lists import router as lists_router
from app.api.reports import router as reports_router
from app.api.jobs import router as jobs_router
from app.api.budgets import router as budgets_router
from app.api.dashboards import router as dashboards_router
from app.api.feed import router as feed_router
from app.api.insights import router as insights_router
from app.api.sap import router as sap_router
from app.api.voice import router as voice_router
from app.core import security
from app.core.config import settings
from app.core.store import Store
from app.integrations.odata import QueryError
from app.integrations.sap_service_layer import (
    SAPServiceLayerClient,
    SAPServiceLayerError
)
from app.llm.base import LLMError
from app.llm.providers import build_provider
from app.services import report_service, scheduler
from app.services.query_service import UnknownEntity
from app.tools.definitions import registry

logging.basicConfig(level=getattr(logging, settings.LOG_LEVEL.upper(), logging.INFO),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
VERSION = "1.5.0"


async def _seed_admin(store: Store):
    if await store.user_count() > 0:
        return

    password = settings.ADMIN_PASSWORD
    generated = not password

    if generated:
        password = secrets.token_urlsafe(12)

    await store.create_user(settings.ADMIN_USERNAME, security.hash_password(password), "admin")

    if generated:
        log.warning("First start: created admin '%s' with generated password: %s  (set ADMIN_PASSWORD to choose one)",
                    settings.ADMIN_USERNAME, password)
    else:
        log.info("First start: created admin '%s' from ADMIN_PASSWORD.", settings.ADMIN_USERNAME)


@asynccontextmanager
async def lifespan(app: FastAPI):
    problems = settings.production_problems()
    if settings.is_production and problems:
        raise RuntimeError("Refusing to start in production:\n - " + "\n - ".join(problems))
    for issue in problems:
        log.warning("Configuration: %s", issue)
    if settings.is_production and not settings.SAP_VERIFY_SSL:
        log.warning("SAP_VERIFY_SSL is false: the Service Layer certificate is not being verified.")

    app.state.sap_client = SAPServiceLayerClient()
    app.state.store = Store(settings.DATABASE_PATH)
    report_service.set_store(app.state.store)
    await _seed_admin(app.state.store)

    app.state.orchestrator = None
    app.state.llm_error = None
    app.state.llm = None

    try:
        app.state.llm = build_provider()
        app.state.orchestrator = Orchestrator(registry, app.state.llm, app.state.store)
    except LLMError as exc:
        app.state.llm_error = str(exc)
        log.warning("AI chat disabled: %s", exc)

    app.state.scheduler_task = None
    if settings.SCHEDULER_ENABLED:
        app.state.scheduler_task = asyncio.create_task(scheduler.loop(app.state))

    yield

    if app.state.scheduler_task is not None:
        app.state.scheduler_task.cancel()
    if app.state.llm is not None:
        await app.state.llm.aclose()
    await app.state.sap_client.close()
    app.state.store.close()


app = FastAPI(
    title=settings.APP_NAME,
    version=VERSION,
    description="AI-powered assistant for SAP Business One",
    lifespan=lifespan,
    docs_url="/docs" if settings.DOCS_ENABLED else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.DOCS_ENABLED else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)

_CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
        "connect-src 'self'; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


@app.middleware("http")
async def request_context(request: Request, call_next):
    """Request id, access log and security headers on every response."""
    rid = request.headers.get("x-request-id", "")[:64] or uuid.uuid4().hex[:12]
    started = time.monotonic()
    try:
        response = await call_next(request)
    except Exception:
        log.exception("Unhandled error [%s] %s %s", rid, request.method, request.url.path)
        response = JSONResponse(status_code=500, content={"detail": "Internal server error.", "request_id": rid})

    ms = int((time.monotonic() - started) * 1000)
    if not request.url.path.startswith("/ui"):
        log.info("%s %s -> %s %dms [%s]", request.method, request.url.path, response.status_code, ms, rid)

    h = response.headers
    h["X-Request-ID"] = rid
    h["X-Content-Type-Options"] = "nosniff"
    h["X-Frame-Options"] = "DENY"
    h["Referrer-Policy"] = "no-referrer"
    h["Permissions-Policy"] = "microphone=(self), camera=(), geolocation=()"
    if request.url.path.startswith("/ui"):
        h["Content-Security-Policy"] = _CSP
        h["Cache-Control"] = "no-cache"
    elif request.url.path.startswith("/api"):
        h["Cache-Control"] = "no-store"
    if request.url.scheme == "https":
        h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


@app.exception_handler(UnknownEntity)
async def unknown_entity_handler(request: Request, exc: UnknownEntity):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(QueryError)
async def query_error_handler(request: Request, exc: QueryError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(SAPServiceLayerError)
async def sap_error_handler(request: Request, exc: SAPServiceLayerError):
    # SAP rejected the query itself (bad field, unknown entity/key): client error.
    # Anything else (network, login, SAP 5xx) is a bad gateway.
    status = exc.status_code if exc.status_code in (400, 404) else 502
    return JSONResponse(status_code=status, content={"detail": str(exc)})


@app.get("/")
async def root():
    return {
        "application": settings.APP_NAME,
        "status": "running",
        "version": VERSION,
        "ui": "/ui/",
        "docs": "/docs"
    }


@app.get("/health")
async def health():
    """Liveness: the process is up."""
    return {"status": "healthy", "version": VERSION}


@app.get("/ready")
async def ready(request: Request):
    """Readiness: the database answers and SAP is reachable."""
    from app.services import dashboard_service
    try:
        await request.app.state.store.user_count()
        db_ok = True
    except Exception:
        db_ok = False
    sap = await dashboard_service.sap_health(request.app.state.sap_client)
    ok = db_ok and sap["connected"]
    return JSONResponse(status_code=200 if ok else 503, content={
        "status": "ready" if ok else "not_ready", "database": db_ok, "sap": sap["connected"],
        "llm": request.app.state.orchestrator is not None})


# /api/sap/* can optionally require a login (PROTECT_SAP_ROUTES=true).
_sap_deps = [Depends(current_user)] if settings.PROTECT_SAP_ROUTES else []

app.include_router(auth_router)
app.include_router(ai_router)
app.include_router(reports_router)
app.include_router(jobs_router)
app.include_router(budgets_router)
app.include_router(dashboards_router)
app.include_router(insights_router)
app.include_router(feed_router)
app.include_router(voice_router)
app.include_router(sap_router, dependencies=_sap_deps)
app.include_router(explorer_router, dependencies=_sap_deps)
app.include_router(lists_router, dependencies=_sap_deps)
app.include_router(analytics_router, dependencies=_sap_deps)

if FRONTEND_DIR.is_dir():
    app.mount("/ui", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="ui")
