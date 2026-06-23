from __future__ import annotations

import logging

from fastapi import FastAPI

from app.api.routes import ask, audit, catalog, health, ingest, search
from app.core.logging_setup import configure_logging
from app.core.settings import get_settings
from app.db import init_db
from services.pageindex_service import configure_env

logger = logging.getLogger(__name__)

settings = get_settings()
configure_logging()
configure_env()
init_db()

app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    summary="FastAPI skeleton for a PageIndex-backed local knowledge base service.",
)


@app.on_event("startup")
async def startup_event():
    """服务启动时执行清理工作。"""
    from services.ingest_job_service import mark_interrupted_jobs_failed
    mark_interrupted_jobs_failed()
    logger.info("Startup cleanup completed")


app.include_router(health.router)
app.include_router(ingest.router)
app.include_router(catalog.router)
app.include_router(ask.router)
app.include_router(search.router)
app.include_router(audit.router)
