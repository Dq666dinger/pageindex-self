"""批量入库服务。

职责：
1. 递归扫描目录，生成 relative_path / category_path
2. 创建 ingest_batches 批次记录
3. 为每个文件创建 ingest_job 并提交后台执行
4. 查询批次进度（计数从 ingest_jobs 实时聚合）
5. 查询批次内文件状态列表

本阶段不做：正式分类树、并发优化、外部队列、复杂规则引擎。
"""
from __future__ import annotations

import fnmatch
import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.settings import get_settings
from app.db import session_scope
from app.models import IngestBatchRecord, IngestJobRecord
from app.schemas import (
    BatchIngestRequest,
    BatchIngestResponse,
    BatchJobRecord,
    BatchStatusResponse,
    IngestRequest,
    ScannedFileItem,
)

logger = logging.getLogger(__name__)

SUPPORTED_EXTS = {".pdf", ".doc", ".docx", ".md", ".markdown"}
SKIP_PREFIXES = ("~$", ".", "._")
SKIP_SUFFIXES = (".tmp", ".bak")


def _matches_patterns(file_path: Path, patterns: list[str]) -> bool:
    """检查文件是否匹配任一 glob pattern。"""
    name = file_path.name.lower()
    for pat in patterns:
        if fnmatch.fnmatch(name, pat.lower()):
            return True
    return False


def _should_skip(file_path: Path) -> bool:
    """跳过隐藏文件、临时文件。"""
    name = file_path.name
    if name.startswith(SKIP_PREFIXES):
        return True
    if name.lower().endswith(SKIP_SUFFIXES):
        return True
    if file_path.is_dir():
        return True
    return False


def _extract_doc_type(file_path: Path) -> str:
    """从文件扩展名推断文档类型。"""
    return file_path.suffix.lstrip(".").lower()


def scan_batch_files(
    source_root: str,
    recursive: bool = True,
    patterns: list[str] | None = None,
    category_depth: int = 1,
) -> list[dict[str, Any]]:
    """递归扫描目录，返回待入库文件列表。

    Returns:
        每个元素包含 source_path / relative_path / category_path / doc_type
    """
    if not patterns:
        patterns = ["*.pdf", "*.doc", "*.docx", "*.md", "*.markdown"]

    root = Path(source_root).expanduser().resolve()
    if not root.exists():
        raise FileNotFoundError(f"Source root not found: {source_root}")
    if not root.is_dir():
        raise NotADirectoryError(f"Source root is not a directory: {source_root}")

    files: list[dict[str, Any]] = []
    iterator = root.rglob("*") if recursive else root.glob("*")

    for file_path in sorted(iterator):
        if _should_skip(file_path):
            continue
        if file_path.suffix.lower() not in SUPPORTED_EXTS:
            continue
        if not _matches_patterns(file_path, patterns):
            continue

        relative = file_path.relative_to(root)
        relative_str = relative.as_posix()

        # category_path: 相对路径去掉文件名，取前 N 层目录
        category_path = ""
        parts = relative.parts[:-1]  # 去掉文件名
        if category_depth > 0 and parts:
            category_path = "/".join(parts[:category_depth])
        elif category_depth > 0:
            category_path = root.name

        files.append({
            "source_path": str(file_path),
            "relative_path": relative_str,
            "category_path": category_path,
            "doc_type": _extract_doc_type(file_path),
        })

    return files


def create_batch(
    scanned_files: list[dict[str, Any]],
    request: BatchIngestRequest,
) -> IngestBatchRecord:
    """创建批量入库批次记录。

    Returns:
        Detached IngestBatchRecord（含 batch_id）。
    """
    batch_id = f"batch-{uuid.uuid4().hex[:12]}"
    now = datetime.now(timezone.utc)

    batch = IngestBatchRecord(
        batch_id=batch_id,
        source_root=str(Path(request.source_root).expanduser().resolve()),
        recursive=request.recursive,
        patterns_json=json.dumps(request.patterns, ensure_ascii=False),
        category_depth=request.category_depth,
        status="queued",
        total_count=len(scanned_files),
        created_at=now,
        started_at=now,
    )

    with session_scope() as session:
        session.add(batch)
        session.flush()
        session.expunge(batch)

    return batch


def submit_batch_jobs(
    batch_id: str,
    batch_row: IngestBatchRecord,
    scanned_files: list[dict[str, Any]],
    request: BatchIngestRequest,
) -> int:
    """为每个扫描到的文件创建 ingest_job 并提交后台执行。

    复用现有 create_job() + submit_job() 链路。

    Returns:
        创建的 job 数量。
    """
    from services.ingest_job_service import create_job, submit_job

    created = 0
    for f in scanned_files:
        source_path = f["source_path"]
        relative_path = f["relative_path"]
        category_path = f["category_path"]
        doc_type = f["doc_type"]

        payload = IngestRequest(
            source_path=source_path,
            doc_name=None,
            doc_type=doc_type,
            source_department=request.source_department,
            security_level=request.security_level,
            tags=request.tags,
            version=request.version,
            owner=request.owner,
        )

        try:
            job = create_job(
                payload,
                batch_id=batch_id,
                source_root=str(Path(request.source_root).expanduser().resolve()),
                relative_path=relative_path,
                category_path=category_path,
            )
            submit_job(job.job_id, payload, job.app_doc_id)
            created += 1
        except Exception:
            logger.exception(
                "Failed to create job for %s in batch %s", source_path, batch_id
            )

    logger.info("Batch %s: submitted %d/%d jobs", batch_id, created, len(scanned_files))
    if created == 0:
        with session_scope() as session:
            batch = session.query(IngestBatchRecord).filter(
                IngestBatchRecord.batch_id == batch_id
            ).one_or_none()
            if batch is not None:
                batch.status = "failed"
                batch.error_message = "No ingest jobs were created"
                batch.finished_at = datetime.now(timezone.utc)
    return created


def refresh_batch_status(batch_id: str) -> None:
    """根据 ingest_jobs 聚合刷新批次状态。"""
    if not batch_id:
        return

    with session_scope() as session:
        batch = session.query(IngestBatchRecord).filter(
            IngestBatchRecord.batch_id == batch_id
        ).one_or_none()
        if batch is None:
            return

        jobs = session.query(IngestJobRecord).filter(
            IngestJobRecord.batch_id == batch_id
        ).all()

        if not jobs:
            return

        statuses = [j.status for j in jobs]
        queued = statuses.count("queued")
        processing = statuses.count("processing")
        completed = statuses.count("completed")
        failed = statuses.count("failed")
        skipped = max((batch.total_count or 0) - len(jobs), 0)

        if queued > 0 or processing > 0:
            batch.status = "processing"
        elif completed > 0 and (failed > 0 or skipped > 0):
            batch.status = "completed_with_errors"
        elif completed > 0 and failed == 0:
            batch.status = "completed"
            batch.finished_at = datetime.now(timezone.utc)
        elif completed == 0 and (failed > 0 or skipped > 0):
            batch.status = "failed"
            batch.finished_at = datetime.now(timezone.utc)


def get_batch_status(batch_id: str) -> BatchStatusResponse | None:
    """查询批次进度。计数从 ingest_jobs 实时聚合。"""
    with session_scope() as session:
        batch = session.query(IngestBatchRecord).filter(
            IngestBatchRecord.batch_id == batch_id
        ).one_or_none()
        if batch is None:
            return None

        jobs = session.query(IngestJobRecord).filter(
            IngestJobRecord.batch_id == batch_id
        ).all()
        statuses = [j.status for j in jobs]
        skipped = max((batch.total_count or 0) - len(jobs), 0)

        return BatchStatusResponse(
            batch_id=batch.batch_id,
            status=batch.status,
            source_root=batch.source_root,
            total_count=batch.total_count,
            queued_count=statuses.count("queued"),
            processing_count=statuses.count("processing"),
            completed_count=statuses.count("completed"),
            failed_count=statuses.count("failed"),
            skipped_count=skipped,
            error_message=batch.error_message or "",
            created_at=batch.created_at.isoformat() if batch.created_at else "",
            started_at=batch.started_at.isoformat() if batch.started_at else "",
            finished_at=batch.finished_at.isoformat() if batch.finished_at else "",
        )


def list_batch_jobs(batch_id: str) -> list[BatchJobRecord]:
    """查询批次内所有文件状态。"""
    with session_scope() as session:
        jobs = (
            session.query(IngestJobRecord)
            .filter(IngestJobRecord.batch_id == batch_id)
            .order_by(IngestJobRecord.relative_path, IngestJobRecord.created_at)
            .all()
        )

        return [
            BatchJobRecord(
                job_id=j.job_id,
                app_doc_id=j.app_doc_id,
                pageindex_doc_id=j.pageindex_doc_id,
                status=j.status,
                source_path=j.source_path,
                relative_path=j.relative_path or "",
                category_path=j.category_path or "",
                doc_name=j.doc_name or "",
                doc_type=j.doc_type or "",
                error_type=j.error_type or "",
                error_message=j.error_message or "",
                latency_ms=j.latency_ms or 0,
            )
            for j in jobs
        ]
