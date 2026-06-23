from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class DocumentRecord(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_doc_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    pageindex_doc_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    doc_name: Mapped[str] = mapped_column(String(255))
    doc_type: Mapped[str] = mapped_column(String(32))
    source_path: Mapped[str] = mapped_column(Text)
    raw_path: Mapped[str] = mapped_column(Text)
    source_department: Mapped[str] = mapped_column(String(128), default="")
    security_level: Mapped[str] = mapped_column(String(64), default="内部")
    tags_json: Mapped[str] = mapped_column(Text, default="[]")
    version: Mapped[str] = mapped_column(String(64), default="1.0")
    owner: Mapped[str] = mapped_column(String(128), default="")
    status: Mapped[str] = mapped_column(String(32), default="completed")
    batch_id: Mapped[str] = mapped_column(String(64), default="")
    source_root: Mapped[str] = mapped_column(Text, default="")
    relative_path: Mapped[str] = mapped_column(Text, default="")
    category_path: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AuditRecord(Base):
    __tablename__ = "audit_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True)
    app_doc_id: Mapped[str] = mapped_column(String(64), index=True)
    question: Mapped[str] = mapped_column(Text)
    selected_pages: Mapped[str] = mapped_column(String(64), default="")
    citations_json: Mapped[str] = mapped_column(Text, default="[]")
    retrieval_trace_json: Mapped[str] = mapped_column(Text, default="[]")
    answer_excerpt: Mapped[str] = mapped_column(Text, default="")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    model: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class IngestJobRecord(Base):
    """异步入库任务表"""
    __tablename__ = "ingest_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    app_doc_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    pageindex_doc_id: Mapped[str] = mapped_column(String(64), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(32), index=True, default="queued")
    source_path: Mapped[str] = mapped_column(Text)
    doc_name: Mapped[str] = mapped_column(String(255), nullable=True)
    doc_type: Mapped[str] = mapped_column(String(32), nullable=True)
    raw_path: Mapped[str] = mapped_column(Text, nullable=True)
    error_type: Mapped[str] = mapped_column(String(128), nullable=True)
    error_message: Mapped[str] = mapped_column(Text, nullable=True)
    progress_message: Mapped[str] = mapped_column(String(255), nullable=True)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    batch_id: Mapped[str] = mapped_column(String(64), nullable=True, index=True)
    source_root: Mapped[str] = mapped_column(Text, default="")
    relative_path: Mapped[str] = mapped_column(Text, default="")
    category_path: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class IngestBatchRecord(Base):
    """批量入库批次表。计数字段不持久化，查询时从 ingest_jobs 实时聚合。"""
    __tablename__ = "ingest_batches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    batch_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    source_root: Mapped[str] = mapped_column(Text)
    recursive: Mapped[bool] = mapped_column(Boolean, default=True)
    patterns_json: Mapped[str] = mapped_column(Text, default="[]")
    category_depth: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    total_count: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SearchCacheRecord(Base):
    """搜索选页缓存表"""
    __tablename__ = "search_cache"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cache_key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    app_doc_id: Mapped[str] = mapped_column(String(64), index=True)
    pageindex_doc_id: Mapped[str] = mapped_column(String(64), index=True)
    document_version: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(255))
    prompt_version: Mapped[str] = mapped_column(String(64))
    question_hash: Mapped[str] = mapped_column(String(64), index=True)
    normalized_question: Mapped[str] = mapped_column(Text)
    decision_json: Mapped[str] = mapped_column(Text)
    hit_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_hit_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=True)
