"""
app/main.py
FastAPI application factory. Registers routers, middleware, and startup events.
"""
import time
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from prometheus_fastapi_instrumentator import Instrumentator

from app.api import config, reviews, webhooks
from app.core.logging import configure_logging, get_logger
from app.core.settings import get_settings

configure_logging()
settings = get_settings()
log = get_logger(__name__)


def create_app() -> FastAPI:
    app = FastAPI(
        title="AI Code Review Bot",
        description="Automated GitHub PR reviews powered by GPT-4 and Claude",
        version="1.0.0",
        docs_url="/docs" if not settings.is_production else None,
        redoc_url="/redoc" if not settings.is_production else None,
    )

    # ── Middleware ─────────────────────────────────────────────────────────
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"] if not settings.is_production else [],
        allow_methods=["GET", "POST", "PUT"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        """Attach a unique request ID to every request for tracing."""
        request_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
        start = time.perf_counter()
        response: Response = await call_next(request)
        duration_ms = (time.perf_counter() - start) * 1000
        response.headers["X-Request-ID"] = request_id
        log.info(
            "http_request",
            method=request.method,
            path=request.url.path,
            status=response.status_code,
            duration_ms=round(duration_ms, 2),
            request_id=request_id,
        )
        return response

    # ── Routers ────────────────────────────────────────────────────────────
    app.include_router(webhooks.router)
    app.include_router(reviews.router)
    app.include_router(config.router)

    # ── Prometheus metrics ─────────────────────────────────────────────────
    Instrumentator().instrument(app).expose(app, endpoint="/metrics")

    # ── Health probes ──────────────────────────────────────────────────────
    @app.get("/health", tags=["ops"])
    async def health():
        return {"status": "ok", "version": "1.0.0"}

    @app.get("/ready", tags=["ops"])
    async def ready():
        """Readiness probe: check DB and Redis are reachable."""
        import redis as redis_lib
        from sqlalchemy import text
        from app.models.db import engine

        checks = {}
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            checks["database"] = "ok"
        except Exception as exc:
            checks["database"] = f"error: {exc}"

        try:
            r = redis_lib.Redis.from_url(settings.redis_url)
            r.ping()
            checks["redis"] = "ok"
        except Exception as exc:
            checks["redis"] = f"error: {exc}"

        all_ok = all(v == "ok" for v in checks.values())
        return {"status": "ready" if all_ok else "degraded", "checks": checks}

    # ── Startup ────────────────────────────────────────────────────────────
    @app.on_event("startup")
    async def on_startup():
        log.info("app_starting", environment=settings.environment)

    @app.on_event("shutdown")
    async def on_shutdown():
        log.info("app_shutting_down")

    return app


app = create_app()
