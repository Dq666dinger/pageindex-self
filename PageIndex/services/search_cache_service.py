"""搜索选页缓存服务。

职责：
1. 生成 cache key
2. 读取未过期缓存
3. 写入缓存
4. 更新 hit_count 和 last_hit_at
5. 清理过期缓存

缓存对象：选页决策（pages, section, select_reason），不缓存完整原文。

缓存 key 组成：
- normalized_question: 归一化问题
- app_doc_id: 应用文档 ID
- pageindex_doc_id: PageIndex 文档 ID
- document_version: 文档版本
- model: 选页模型
- prompt_version: 选页 prompt 版本
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError

from app.core.settings import get_settings
from app.db import session_scope
from app.models import SearchCacheRecord

logger = logging.getLogger(__name__)


def normalize_question(question: str) -> str:
    """归一化问题：strip、连续空白压成单个空格、英文统一 lower。"""
    q = question.strip()
    q = re.sub(r"\s+", " ", q)
    q = q.lower()
    return q


def compute_cache_key(
    normalized_question: str,
    app_doc_id: str,
    pageindex_doc_id: str,
    document_version: str,
    model: str,
    prompt_version: str,
) -> str:
    """计算缓存 key（sha256）。"""
    fields = {
        "normalized_question": normalized_question,
        "app_doc_id": app_doc_id,
        "pageindex_doc_id": pageindex_doc_id,
        "document_version": document_version,
        "model": model,
        "prompt_version": prompt_version,
    }
    raw = json.dumps(fields, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def compute_question_hash(normalized_question: str) -> str:
    """计算归一化问题的 hash。"""
    return hashlib.sha256(normalized_question.encode("utf-8")).hexdigest()


def lookup_cache(
    app_doc_id: str,
    pageindex_doc_id: str,
    document_version: str,
    model: str,
    question: str,
) -> dict | None:
    """查询未过期缓存。

    Returns:
        缓存的选页决策 dict，或 None（未命中）。
    """
    settings = get_settings()
    if not settings.search_cache_enabled:
        return None

    normalized = normalize_question(question)
    cache_key = compute_cache_key(
        normalized_question=normalized,
        app_doc_id=app_doc_id,
        pageindex_doc_id=pageindex_doc_id,
        document_version=document_version,
        model=model,
        prompt_version=settings.search_cache_prompt_version,
    )

    now = datetime.now(timezone.utc)
    with session_scope() as session:
        record = session.query(SearchCacheRecord).filter(
            SearchCacheRecord.cache_key == cache_key,
            SearchCacheRecord.expires_at > now,
        ).one_or_none()

        if record is None:
            return None

        # 更新命中次数
        record.hit_count = (record.hit_count or 0) + 1
        record.last_hit_at = now

        try:
            decision = json.loads(record.decision_json)
        except (json.JSONDecodeError, TypeError):
            return None

        return decision


def write_cache(
    app_doc_id: str,
    pageindex_doc_id: str,
    document_version: str,
    model: str,
    question: str,
    decision: dict,
) -> None:
    """写入缓存。处理唯一键冲突（并发写入时忽略）。"""
    settings = get_settings()
    if not settings.search_cache_enabled:
        return

    normalized = normalize_question(question)
    cache_key = compute_cache_key(
        normalized_question=normalized,
        app_doc_id=app_doc_id,
        pageindex_doc_id=pageindex_doc_id,
        document_version=document_version,
        model=model,
        prompt_version=settings.search_cache_prompt_version,
    )
    question_hash = compute_question_hash(normalized)

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=settings.search_cache_ttl_seconds)

    try:
        with session_scope() as session:
            record = SearchCacheRecord(
                cache_key=cache_key,
                app_doc_id=app_doc_id,
                pageindex_doc_id=pageindex_doc_id,
                document_version=document_version,
                model=model,
                prompt_version=settings.search_cache_prompt_version,
                question_hash=question_hash,
                normalized_question=normalized,
                decision_json=json.dumps(decision, ensure_ascii=False),
                hit_count=0,
                expires_at=expires_at,
            )
            session.add(record)
    except IntegrityError:
        # 唯一键冲突，忽略（并发写入时另一个已写入）
        logger.debug("Cache key already exists, ignoring: %s", cache_key)


def invalidate_cache(
    app_doc_id: str | None = None,
    pageindex_doc_id: str | None = None,
) -> int:
    """使缓存失效。返回删除的记录数。"""
    if app_doc_id is None and pageindex_doc_id is None:
        return 0

    with session_scope() as session:
        query = session.query(SearchCacheRecord)
        if app_doc_id is not None:
            query = query.filter(SearchCacheRecord.app_doc_id == app_doc_id)
        if pageindex_doc_id is not None:
            query = query.filter(SearchCacheRecord.pageindex_doc_id == pageindex_doc_id)

        count = query.delete()
        return count


def cleanup_expired() -> int:
    """清理过期缓存。返回删除的记录数。"""
    now = datetime.now(timezone.utc)
    with session_scope() as session:
        count = session.query(SearchCacheRecord).filter(
            SearchCacheRecord.expires_at <= now
        ).delete()
        return count
