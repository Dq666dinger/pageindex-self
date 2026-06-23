"""异步入库任务管理服务。

职责：
1. 创建 job（预生成 app_doc_id）
2. 提交后台执行
3. 查询 job 状态
4. 更新状态和错误信息
5. 调用现有 ingest_document() 完成实际入库

P0 限制：
- 默认最多 1 个入库任务同时执行
- Uvicorn 只允许单 worker 运行
- 进程启动时清理 processing 状态的旧 job
"""
from __future__ import annotations

import logging
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from app.core.settings import get_settings
from app.db import session_scope
from app.models import DocumentRecord, IngestJobRecord
from app.schemas import IngestRequest

logger = logging.getLogger(__name__)

# 后台任务线程池（P0 阶段默认单并发）
_executor_lock = threading.Lock()
_executor: ThreadPoolExecutor | None = None
_executor_workers: int | None = None


def _get_executor() -> ThreadPoolExecutor:
    """Return a process-local ingest executor with configured concurrency."""
    global _executor, _executor_workers

    settings = get_settings()
    max_workers = max(1, settings.ingest_max_concurrent)
    with _executor_lock:
        if _executor is None or _executor_workers != max_workers:
            _executor = ThreadPoolExecutor(
                max_workers=max_workers,
                thread_name_prefix="ingest-job",
            )
            _executor_workers = max_workers
        return _executor


def mark_interrupted_jobs_failed() -> None:
    """进程启动时，将 processing 状态的旧 job 标记为 failed。"""
    try:
        with session_scope() as session:
            interrupted = session.query(IngestJobRecord).filter(
                IngestJobRecord.status == "processing"
            ).all()
            for job in interrupted:
                job.status = "failed"
                job.error_type = "ProcessRestarted"
                job.error_message = "Process restarted while job was running"
                job.finished_at = datetime.now(timezone.utc)
            if interrupted:
                logger.info("Marked %d interrupted jobs as failed", len(interrupted))
    except Exception as e:
        logger.error("Failed to mark interrupted jobs: %s", e)


def create_job(
    payload: IngestRequest,
    batch_id: str = "",
    source_root: str = "",
    relative_path: str = "",
    category_path: str = "",
) -> IngestJobRecord:
    """创建异步入库任务。

    提交前同步校验 source_path 是否存在、类型是否支持。
    校验失败直接抛异常，不创建失败 job。

    Args:
        batch_id: 可选，批量入库批次 ID。
        source_root: 可选，批量入库扫描根目录。
        relative_path: 可选，文件在根目录下的相对路径。
        category_path: 可选，从相对路径推导的目录分类。
    """
    source_path = Path(payload.source_path).expanduser().resolve()
    if not source_path.exists():
        raise FileNotFoundError(f"Source file not found: {source_path}")

    doc_type = (payload.doc_type or source_path.suffix.lstrip(".")).lower()
    if doc_type not in {"pdf", "md", "markdown", "docx", "doc"}:
        raise ValueError(f"Unsupported document type: {doc_type}")

    # job_id / app_doc_id 唯一性防御：重试最多 5 次。
    # app_doc_id 同时存在于 ingest_jobs 和 documents，两个表都要检查。
    max_retries = 5
    for attempt in range(max_retries):
        job_id = f"job-{uuid.uuid4().hex[:12]}"
        app_doc_id = f"doc-{uuid.uuid4().hex[:12]}"
        with session_scope() as session:
            existing_job = session.query(IngestJobRecord).filter(
                (IngestJobRecord.app_doc_id == app_doc_id)
                | (IngestJobRecord.job_id == job_id)
            ).one_or_none()
            existing_doc = session.query(DocumentRecord).filter(
                DocumentRecord.app_doc_id == app_doc_id
            ).one_or_none()
            if existing_job is None and existing_doc is None:
                job = IngestJobRecord(
                    job_id=job_id,
                    app_doc_id=app_doc_id,
                    status="queued",
                    source_path=str(source_path),
                    doc_name=payload.doc_name or source_path.name,
                    doc_type=doc_type,
                    progress_message="queued",
                    batch_id=batch_id if batch_id else None,
                    source_root=source_root,
                    relative_path=relative_path,
                    category_path=category_path,
                )
                session.add(job)
                return job

    raise RuntimeError("Failed to generate unique job_id/app_doc_id after 5 attempts")


def _run_ingest_job(job_id: str, payload: IngestRequest, app_doc_id: str) -> None:
    """后台执行入库任务。"""
    started_at = datetime.now(timezone.utc)
    started_perf = time.perf_counter()

    # 更新状态为 processing
    batch_id = ""
    source_root = ""
    relative_path = ""
    category_path = ""
    with session_scope() as session:
        job = session.query(IngestJobRecord).filter(IngestJobRecord.job_id == job_id).one_or_none()
        if job is None:
            logger.error("Job %s not found", job_id)
            return
        job.status = "processing"
        job.started_at = started_at
        job.progress_message = "processing"
        batch_id = job.batch_id or ""
        source_root = job.source_root or ""
        relative_path = job.relative_path or ""
        category_path = job.category_path or ""

    try:
        # 调用现有入库函数
        from services.ingest_service import ingest_document

        # 更新进度：复制源文件
        _update_progress(job_id, "copying source file")

        # 执行入库
        _update_progress(job_id, "converting and indexing")
        response = ingest_document(
            payload,
            app_doc_id=app_doc_id,
            batch_id=batch_id,
            source_root=source_root,
            relative_path=relative_path,
            category_path=category_path,
        )

        # 入库成功，更新 job 状态
        latency_ms = int((time.perf_counter() - started_perf) * 1000)
        with session_scope() as session:
            job = session.query(IngestJobRecord).filter(IngestJobRecord.job_id == job_id).one_or_none()
            if job is not None:
                job.status = "completed"
                job.pageindex_doc_id = response.pageindex_doc_id
                job.raw_path = response.raw_path
                job.progress_message = "completed"
                job.latency_ms = latency_ms
                job.finished_at = datetime.now(timezone.utc)

        logger.info("Job %s completed in %dms: %s", job_id, latency_ms, app_doc_id)

        # 刷新批次状态
        if batch_id:
            try:
                from services.batch_ingest_service import refresh_batch_status
                refresh_batch_status(batch_id)
            except Exception:
                logger.exception("Failed to refresh batch status for %s", batch_id)

    except Exception as e:
        # 入库失败，更新 job 状态
        latency_ms = int((time.perf_counter() - started_perf) * 1000)
        error_type = type(e).__name__
        error_message = str(e)
        logger.error("Job %s failed: %s: %s", job_id, error_type, error_message)
        logger.error(traceback.format_exc())

        with session_scope() as session:
            job = session.query(IngestJobRecord).filter(IngestJobRecord.job_id == job_id).one_or_none()
            if job is not None:
                job.status = "failed"
                job.error_type = error_type
                job.error_message = error_message
                job.progress_message = "failed"
                job.latency_ms = latency_ms
                job.finished_at = datetime.now(timezone.utc)

        # 刷新批次状态
        if batch_id:
            try:
                from services.batch_ingest_service import refresh_batch_status
                refresh_batch_status(batch_id)
            except Exception:
                logger.exception("Failed to refresh batch status for %s", batch_id)


def _update_progress(job_id: str, message: str) -> None:
    """更新 job 进度信息。"""
    try:
        with session_scope() as session:
            job = session.query(IngestJobRecord).filter(IngestJobRecord.job_id == job_id).one_or_none()
            if job is not None:
                job.progress_message = message
    except Exception as e:
        logger.warning("Failed to update job progress: %s", e)


def submit_job(job_id: str, payload: IngestRequest, app_doc_id: str) -> None:
    """提交后台任务执行。"""
    settings = get_settings()
    if not settings.ingest_async_enabled:
        raise RuntimeError("Async ingest is disabled")

    # ThreadPoolExecutor queues extra jobs when ingest_max_concurrent is 1.
    _get_executor().submit(_run_ingest_job, job_id, payload, app_doc_id)


def get_job_status(job_id: str) -> IngestJobRecord | None:
    """查询 job 状态。"""
    with session_scope() as session:
        job = session.query(IngestJobRecord).filter(IngestJobRecord.job_id == job_id).one_or_none()
        if job is not None:
            # Detach from session to make it usable outside
            session.expunge(job)
        return job
