import logging
import traceback

from fastapi import APIRouter, HTTPException

from app.core.settings import get_settings
from app.schemas import (
    BatchIngestRequest,
    BatchIngestResponse,
    BatchJobRecord,
    BatchStatusResponse,
    IngestJobResponse,
    IngestJobStatusResponse,
    IngestRequest,
    IngestResponse,
    ScannedFileItem,
)
from services.batch_ingest_service import (
    create_batch,
    get_batch_status,
    list_batch_jobs,
    scan_batch_files,
    submit_batch_jobs,
)
from services.ingest_service import ingest_document
from services.ingest_job_service import create_job, get_job_status, submit_job

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ingest", tags=["ingest"])


@router.post("", response_model=IngestResponse)
def ingest(payload: IngestRequest) -> IngestResponse:
    """同步入库接口 - 保持原有行为不变。"""
    try:
        return ingest_document(payload)
    except FileNotFoundError as e:
        logger.warning(f"Ingest validation error: {e}")
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        logger.warning(f"Ingest validation error: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Ingest failed: {type(e).__name__}: {e}")
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {str(e)}")


@router.post("/async", response_model=IngestJobResponse)
def ingest_async(payload: IngestRequest) -> IngestJobResponse:
    """异步入库接口 - 快速返回 job_id，后台执行入库。"""
    settings = get_settings()
    if not settings.ingest_async_enabled:
        raise HTTPException(status_code=503, detail="Async ingest is disabled")

    try:
        # 提交前同步校验（source_path 存在、类型支持）
        job = create_job(payload)

        # 提交后台任务
        submit_job(job.job_id, payload, job.app_doc_id)

        return IngestJobResponse(
            job_id=job.job_id,
            app_doc_id=job.app_doc_id,
            status="queued",
            status_url=f"/ingest/jobs/{job.job_id}",
        )
    except FileNotFoundError as e:
        logger.warning(f"Ingest async validation error: {e}")
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        logger.warning(f"Ingest async validation error: {e}")
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Ingest async failed: {type(e).__name__}: {e}")
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {str(e)}")


@router.get("/jobs/{job_id}", response_model=IngestJobStatusResponse)
def get_job(job_id: str) -> IngestJobStatusResponse:
    """查询异步入库任务状态。"""
    job = get_job_status(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")

    return IngestJobStatusResponse(
        job_id=job.job_id,
        app_doc_id=job.app_doc_id,
        pageindex_doc_id=job.pageindex_doc_id,
        doc_name=job.doc_name,
        doc_type=job.doc_type,
        raw_path=job.raw_path,
        status=job.status,
        progress_message=job.progress_message,
        error_type=job.error_type,
        error_message=job.error_message,
        latency_ms=job.latency_ms or 0,
    )


# ---------------------------------------------------------------------------
# 批量入库接口
# ---------------------------------------------------------------------------


@router.post("/batch", response_model=BatchIngestResponse)
def ingest_batch(payload: BatchIngestRequest) -> BatchIngestResponse:
    """批量入库接口。

    dry_run=true：只扫描目录，返回预览文件列表。
    dry_run=false：扫描 → 创建批次 → 为每个文件创建 job → 后台串行入库。
    """
    try:
        scanned = scan_batch_files(
            source_root=payload.source_root,
            recursive=payload.recursive,
            patterns=payload.patterns,
            category_depth=payload.category_depth,
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except NotADirectoryError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if not scanned:
        raise HTTPException(
            status_code=400,
            detail=f"No supported files found in: {payload.source_root}",
        )

    # dry_run 模式：只返回预览
    if payload.dry_run:
        return BatchIngestResponse(
            batch_id=None,
            status="dry_run",
            source_root=str(payload.source_root),
            total_count=len(scanned),
            items=[
                ScannedFileItem(
                    source_path=f["source_path"],
                    relative_path=f["relative_path"],
                    category_path=f["category_path"],
                    doc_type=f["doc_type"],
                )
                for f in scanned
            ],
        )

    # 正式入库模式
    settings = get_settings()
    if not settings.ingest_async_enabled:
        raise HTTPException(status_code=503, detail="Async ingest is disabled")

    try:
        batch = create_batch(scanned, payload)
        created = submit_batch_jobs(batch.batch_id, batch, scanned, payload)

        return BatchIngestResponse(
            batch_id=batch.batch_id,
            status=batch.status,
            source_root=batch.source_root,
            total_count=len(scanned),
            queued_count=created,
            skipped_count=len(scanned) - created,
            status_url=f"/ingest/batch/{batch.batch_id}",
            jobs_url=f"/ingest/batch/{batch.batch_id}/jobs",
        )
    except Exception as e:
        logger.error(f"Batch ingest failed: {type(e).__name__}: {e}")
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {str(e)}")


@router.get("/batch/{batch_id}", response_model=BatchStatusResponse)
def get_batch(batch_id: str) -> BatchStatusResponse:
    """查询批量入库批次进度。"""
    status = get_batch_status(batch_id)
    if status is None:
        raise HTTPException(status_code=404, detail=f"Batch not found: {batch_id}")
    return status


@router.get("/batch/{batch_id}/jobs", response_model=list[BatchJobRecord])
def get_batch_jobs(batch_id: str) -> list[BatchJobRecord]:
    """查询批次内所有文件状态。"""
    # 先确认批次存在
    if get_batch_status(batch_id) is None:
        raise HTTPException(status_code=404, detail=f"Batch not found: {batch_id}")
    return list_batch_jobs(batch_id)
