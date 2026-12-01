#!/usr/bin/env python3
"""
Main entry point for starting the URL Shortener backend.

This script handles:
1. Setting up logging
2. Initializing databases (PostgreSQL, MongoDB, Redis)
3. Starting Kafka consumers for message processing
4. Starting scheduled cleanup workers

All Kafka workers now use a connection pool with exponential backoff
to handle intermittent connection drops gracefully.
"""

import os
import sys
from pathlib import Path

# Ensure src/ is importable when running as a script
sys.path.insert(0, str(Path(__file__).parent.parent))

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

import src.shared.events.kafka as kafka_module
from src.admin.routes import admin
from src.analytics.routes import analytics, audit_logs
from src.analytics.workers.aggregation_worker import start_worker as start_aggregation_worker
from src.analytics.workers.analytics_worker import consume_url_clicked_events
from src.identity.routes import api_keys, auth, profile
from src.identity.services.email_service import EmailService
from src.links.routes import bulk, favorites, folders, redirect, tags, urls
from src.shared import get_logger, setup_logging
from src.shared.core.config import settings
from src.shared.core.database import check_db_health, engine, init_db
from src.shared.core.http_client import close_http_client, init_http_client
from src.shared.core.mongodb import init_mongodb
from src.shared.core.redis import init_redis, redis_client
from src.shared.core.tracing import (
    get_app_metrics_text,
    init_metrics,
    init_tracing,
    instrument_fastapi,
    instrument_redis,
    instrument_sqlalchemy,
)
from src.shared.errors.base import AppError
from src.shared.events.kafka import close_kafka, init_kafka
from src.shared.middleware.audit import AuditContextMiddleware
from src.shared.middleware.metrics import MetricsMiddleware
from src.shared.middleware.rate_limit import RateLimitMiddleware
from src.shared.middleware.security_headers import SecurityHeadersMiddleware
from src.shared.middleware.tracing import TracingMiddleware
from src.webhooks.routes import webhook_receiver, webhooks
from src.webhooks.workers.dlq_replay_worker import consume_dlq_replay
from src.webhooks.workers.metadata_worker import consume_url_created
from src.webhooks.workers.webhook_click_consumer import consume_url_clicked_webhooks
from src.webhooks.workers.webhook_retry_worker import start_worker as start_webhook_retry_worker
from src.workspaces.routes import workspaces


def metrics_endpoint() -> PlainTextResponse:
    """Prometheus-compatible /metrics scrape endpoint (Layer-1 local truth).

    Serves the same instruments that are OTLP-exported to the Layer-2
    collector, in Prometheus text format — a vendor-independent copy that
    stays scrapeable even when the collector / New Relic are unreachable.
    """
    return PlainTextResponse(
        content=get_app_metrics_text(),
        media_type="text/plain; version=0.0.4",
    )


def create_app(lifespan_override=None):
    app = FastAPI(
        title="URL Shortener",
        description="Enterprise URL Shortener API",
        version="1.0.0",
        lifespan=lifespan_override,
    )

    # Configure CORS — explicit origins only (browsers reject * with credentials)
    _cors_origins = [origin.strip() for origin in os.getenv("ALLOWED_ORIGINS", settings.FRONTEND_URL).split(",") if origin.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Configure middleware (order matters)
    app.add_middleware(MetricsMiddleware)
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(AuditContextMiddleware)
    app.add_middleware(TracingMiddleware)
    # Outermost: headers must also be present on error/429 responses produced
    # by the other middleware, not just on successful route responses.
    app.add_middleware(SecurityHeadersMiddleware)

    # Exception handlers
    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "error_code": exc.error_code},
            headers=exc.headers,
        )

    # Health check – must be registered before the catch-all /{short_code}
    @app.get("/health")
    async def health():
        db_ok = await check_db_health()
        try:
            await redis_client.ping()
            redis_ok = True
        except Exception:
            redis_ok = False
        status = 503 if not db_ok or not redis_ok else 200
        return JSONResponse(
            status_code=status,
            content={
                "status": "unhealthy" if status == 503 else "healthy",
                "database": db_ok,
                "redis": redis_ok,
                "kafka": kafka_module.producer is not None,
                # A missing Gmail grant is a production misconfiguration that
                # used to be invisible: password resets and invites accepted
                # the request and silently delivered nothing. Expose it here
                # so the deploy check can prove mail is actually configured.
                "email_configured": EmailService.is_configured(),
            },
        )

    # Warm-up probe for free-tier hosts (Render/Neon sleep after inactivity):
    # the login page fires this so the DB compute is awake by the time the
    # OAuth callback lands, instead of paying the cold start on the critical
    # path. Best-effort — always 200, never surfaces errors to the client.
    @app.get("/api/v1/ping")
    async def ping():
        try:
            await check_db_health()
        except Exception:
            pass
        try:
            await redis_client.ping()
        except Exception:
            pass
        return JSONResponse({"status": "ok"})

    # Prometheus scrape endpoint — local, vendor-independent metrics (keeps
    # working when the Layer-2 collector / New Relic are unreachable).
    app.add_api_route(
        "/metrics",
        metrics_endpoint,
        methods=["GET"],
        include_in_schema=False,
    )

    # Include routers (bulk must be before urls to avoid /urls/{id}/qr catching /urls/bulk/qr)
    app.include_router(auth.router, prefix="/api/v1")
    app.include_router(bulk.router, prefix="/api/v1")
    app.include_router(urls.router, prefix="/api/v1")
    app.include_router(profile.router, prefix="/api/v1")
    app.include_router(workspaces.router, prefix="/api/v1")
    app.include_router(favorites.router, prefix="/api/v1")
    app.include_router(folders.router, prefix="/api/v1")
    app.include_router(tags.router, prefix="/api/v1")
    app.include_router(admin.router, prefix="/api/v1")
    app.include_router(analytics.router, prefix="/api/v1")
    app.include_router(api_keys.router, prefix="/api/v1")
    app.include_router(audit_logs.router, prefix="/api/v1")
    app.include_router(webhook_receiver.router, prefix="/api/v1")
    app.include_router(webhooks.router, prefix="/api/v1")
    app.include_router(redirect.router, tags=["redirect"])

    return app


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan management"""
    setup_logging()
    logger = get_logger()

    # Silence noisy aiokafka reconnection retry logs (these are automatic retries, not real errors)
    import logging as _logging
    _logging.getLogger("aiokafka").setLevel(_logging.ERROR)
    _logging.getLogger("aiokafka.conn").setLevel(_logging.ERROR)
    _logging.getLogger("aiokafka.consumer").setLevel(_logging.ERROR)
    _logging.getLogger("aiokafka.producer").setLevel(_logging.ERROR)

    try:
        init_tracing()
        init_metrics()
    except Exception as e:
        logger.warning("Tracing/metrics init failed: %s", e)

    try:
        instrument_fastapi(app)
        instrument_sqlalchemy(engine)
    except Exception as e:
        logger.warning("FastAPI/SQLAlchemy instrumentation failed: %s", e)

    # Initialize databases
    try:
        await init_db()
        logger.info("Database connection verified.")
    except Exception as e:
        logger.warning("Database connection failed: %s", e)

    try:
        await init_redis()
        logger.info("Redis (Upstash) connected successfully.")
        instrument_redis(redis_client)
    except Exception as e:
        logger.warning("Redis connection failed: %s", e)

    try:
        await init_mongodb()
        logger.info("MongoDB (Atlas) connected successfully.")
    except Exception as e:
        logger.warning("MongoDB connection failed: %s", e)

    try:
        await init_kafka()
        logger.info("Kafka connected successfully.")
    except Exception as e:
        logger.warning("Kafka connection failed (consumers will retry): %s", e)

    await init_http_client()

    # Start background workers (skip if running them separately)
    if not os.environ.get("STANDALONE_WORKERS"):
        logger.info("Starting URL Shortener workers...")
        # Tell the polling workers NOT to install their own SIGTERM/SIGINT
        # handlers — that would clobber uvicorn's and hang graceful shutdown.
        os.environ["EMBEDDED_WORKERS"] = "1"

        analytics_task = asyncio.create_task(consume_url_clicked_events())
        metadata_task = asyncio.create_task(consume_url_created())
        webhook_click_task = asyncio.create_task(consume_url_clicked_webhooks())
        webhook_retry_task = asyncio.create_task(start_webhook_retry_worker())
        aggregation_task = asyncio.create_task(start_aggregation_worker())
        dlq_replay_task = asyncio.create_task(consume_dlq_replay())

        yield

        logger.info("Shutting down URL Shortener workers...")
        tasks = [analytics_task, metadata_task, webhook_click_task, webhook_retry_task, aggregation_task, dlq_replay_task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*[task if task.done() else asyncio.wait_for(task, timeout=5) for task in tasks], return_exceptions=True)
    else:
        logger.info("Workers NOT started in backend (running separately)")
        yield

    await close_http_client()
    await close_kafka()
    logger.info("Shutdown complete.")


app = create_app(lifespan_override=lifespan)


if __name__ == "__main__":
    # Render injects PORT; HOST is configurable too (default 0.0.0.0).
    port = settings.PORT

    print(f"Starting URL Shortener on port {port}...")
    print("Consumers: analytics, metadata, webhook-click")
    print("Scheduled workers: webhook-retry, aggregation (includes soft-delete purge)")

    # Start the application
    import uvicorn

    uvicorn.run(
        "src.main:app",
        host=settings.HOST,
        port=port,
        log_level="info",
        reload=False,
        access_log=False,
    )
