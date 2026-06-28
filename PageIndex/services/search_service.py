"""Search service — 纯检索 + 多文档检索的流程编排。

职责边界：
- retrieval_core：证据提取原子能力
- 本模块：/search 与 /search/multi 的流程编排（匹配文档、top-k 选择）
- 上层 Agent：拿到原文后自行决定如何回答
"""
from __future__ import annotations

import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from litellm import completion

from app.core.settings import get_settings
from app.db import session_scope
from app.models import DocumentRecord
from app.schemas import SearchRequest, SearchResponse
from services import retrieval_core

logger = logging.getLogger(__name__)

# P2 常量
PREFILTER_LIMIT = 40
TOP_K_MAX = 10
MULTI_SEARCH_CONCURRENCY = 4


# ---------------------------------------------------------------------------
# 文档匹配（单文档场景）
# ---------------------------------------------------------------------------


def match_document(
    question: str,
    model: str,
    timeout: int = 30,
    category_path: str | None = None,
    include_subcategories: bool = False,
) -> tuple[str, str]:
    """从 searchable 文档中匹配最相关的文档。

    Returns:
        (app_doc_id, doc_name)
    """
    with session_scope() as session:
        query = retrieval_core.apply_searchable_filter(session.query(DocumentRecord))
        if category_path:
            query = retrieval_core.apply_category_filter(query, category_path, include_subcategories)
        rows = query.all()
        if not rows:
            if category_path:
                raise ValueError(
                    f"No documents found in category: {category_path}"
                    + (" (including subcategories)" if include_subcategories else "")
                )
            raise ValueError("No searchable documents available in the database.")

        doc_list = [(row.app_doc_id, row.doc_name) for row in rows]

    if len(doc_list) == 1:
        return doc_list[0][0], doc_list[0][1]

    doc_options = "\n".join(f"{i+1}. {name}" for i, (_, name) in enumerate(doc_list))
    prompt = f"""你是文档匹配助手。根据用户问题，从文档列表中选择最相关的文档。
只返回文档序号，不要其他内容。

文档列表：
{doc_options}

用户问题：
{question}
"""

    response = completion(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        temperature=0,
        timeout=timeout,
    )
    content = response.choices[0].message.content or ""

    match = re.search(r"\d+", content)
    if match:
        idx = int(match.group(0)) - 1
        if 0 <= idx < len(doc_list):
            return doc_list[idx][0], doc_list[idx][1]

    return doc_list[0][0], doc_list[0][1]


# ---------------------------------------------------------------------------
# 主检索逻辑
# ---------------------------------------------------------------------------


def search_document(payload: SearchRequest) -> SearchResponse:
    """纯检索：匹配文档 + 调 retrieval_core 提取证据。"""
    settings = get_settings()
    model = payload.model or settings.select_model
    started = time.perf_counter()
    retrieval_trace: list[dict[str, Any]] = []

    # Step 1: 匹配文档
    t0 = time.perf_counter()
    if payload.app_doc_id:
        app_doc_id = payload.app_doc_id
        with session_scope() as session:
            row = session.query(DocumentRecord).filter(
                DocumentRecord.app_doc_id == app_doc_id
            ).one_or_none()
            if row is None:
                raise ValueError(f"Document not found: {app_doc_id}")
            if row.status != "completed":
                raise ValueError("Document is disabled and not searchable")
            doc_name = row.doc_name
        retrieval_trace.append({
            "step": 1, "action": "resolve_document",
            "detail": f"指定文档: {doc_name}",
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        })
    else:
        app_doc_id, doc_name = match_document(
            payload.question, model,
            timeout=settings.llm_timeout_seconds,
            category_path=payload.category_path,
            include_subcategories=payload.include_subcategories,
        )
        detail = f"自动匹配: {doc_name}"
        if payload.category_path:
            detail += f" (category: {payload.category_path})"
        retrieval_trace.append({
            "step": 1, "action": "match_document",
            "detail": detail,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        })

    # Step 2: 获取 doc 信息
    t0 = time.perf_counter()
    with session_scope() as session:
        row = session.query(DocumentRecord).filter(
            DocumentRecord.app_doc_id == app_doc_id
        ).one_or_none()
        if row is None:
            raise ValueError(f"Document not found: {app_doc_id}")
    retrieval_trace.append({
        "step": 2, "action": "load_document",
        "detail": f"pageindex_doc_id={row.pageindex_doc_id}",
        "latency_ms": int((time.perf_counter() - t0) * 1000),
    })

    # Step 3: 统一证据提取
    t0 = time.perf_counter()
    evidence = retrieval_core.extract_document_evidence(
        doc=row,
        question=payload.question,
        model=model,
        timeout=settings.llm_timeout_seconds,
        cache_enabled=settings.search_cache_enabled,
        cache_prompt_version=settings.search_cache_prompt_version,
    )
    retrieval_trace.append({
        "step": 3,
        "action": "cache_lookup",
        "detail": f"cache_{evidence['cache_status']}",
        "latency_ms": 0,
    })
    retrieval_trace.append({
        "step": 4, "action": "extract_evidence",
        "detail": f"pages={evidence['pages']} cache={evidence['cache_status']}",
        "latency_ms": int((time.perf_counter() - t0) * 1000),
    })

    latency_ms = int((time.perf_counter() - started) * 1000)

    if latency_ms > settings.slow_search_threshold_ms:
        logger.warning("Slow search: %dms, doc=%s, question=%s",
                       latency_ms, app_doc_id, payload.question[:50])

    return SearchResponse(
        app_doc_id=app_doc_id,
        doc_name=evidence["doc_name"],
        question=payload.question,
        pages=evidence["pages"],
        section=evidence["section"],
        content=evidence["content"],
        select_reason=evidence["select_reason"],
        retrieval_trace=retrieval_trace,
        latency_ms=latency_ms,
        model=model,
    )


# ---------------------------------------------------------------------------
# P2 多文档检索
# ---------------------------------------------------------------------------


def _lightweight_prefilter(
    question: str,
    candidates: list[DocumentRecord],
    limit: int = PREFILTER_LIMIT,
) -> list[DocumentRecord]:
    """轻量关键词预筛。"""
    if len(candidates) <= limit:
        return candidates

    chinese = re.findall(r"[\u4e00-\u9fff]{2,}", question)
    keywords = [w for w in chinese if len(w) >= 2]
    if not keywords:
        kw_set = set(w for w in re.findall(r"\w+", question.lower()) if len(w) >= 2)
    else:
        kw_set = set(keywords)

    if not kw_set:
        return candidates[:limit]

    def _score(doc: DocumentRecord) -> int:
        text = (
            (doc.doc_name or "") + " " +
            (doc.category_path or "") + " " +
            (doc.tags_json or "")
        ).lower()
        return sum(1 for kw in kw_set if kw.lower() in text)

    scored = sorted(candidates, key=_score, reverse=True)
    return scored[:limit]


def _select_top_k_documents(
    question: str,
    candidates: list[DocumentRecord],
    top_k: int,
    model: str,
    timeout: int = 30,
) -> list[DocumentRecord]:
    """LLM 从候选列表中按相关性降序选出 top-k 文档。"""
    k = min(top_k, len(candidates))
    if k == 0:
        return []
    if len(candidates) == 1:
        return list(candidates)

    doc_options = "\n".join(
        f"{i+1}. {doc.doc_name} [{doc.category_path or '未分类'}]"
        for i, doc in enumerate(candidates)
    )
    prompt = f"""你是文档检索助手。从以下文档列表中选出最相关的 {k} 个文档。
按相关性从高到低输出文档序号（每行一个），不要其他内容。

文档列表：
{doc_options}

用户问题：
{question}

最相关的 {k} 个文档序号（降序）："""

    try:
        response = completion(
            model=model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
            timeout=timeout,
        )
        content = response.choices[0].message.content or ""
    except Exception as e:
        logger.warning("LLM select top-k failed: %s, using fallback", e)
        return candidates[:k]

    indices = []
    for m in re.finditer(r"\d+", content):
        idx = int(m.group(0)) - 1
        if 0 <= idx < len(candidates) and idx not in indices:
            indices.append(idx)
        if len(indices) >= k:
            break

    if not indices:
        return candidates[:k]
    return [candidates[i] for i in indices]


def multi_search_document(payload) -> "MultiSearchResponse":
    """多文档检索：过滤候选 → 预筛 → LLM 选 top-k → 并行逐文档提取证据。"""
    from app.schemas import MultiSearchResponse, MultiSearchScope, MultiSearchSnippet

    settings = get_settings()
    model = payload.model or settings.select_model
    top_k = min(max(payload.top_k_documents, 1), TOP_K_MAX)

    started = time.perf_counter()
    retrieval_trace: list[dict[str, Any]] = []

    # Step 1: 查候选文档（仅 completed）
    t0 = time.perf_counter()
    with session_scope() as session:
        query = retrieval_core.apply_searchable_filter(session.query(DocumentRecord))
        if payload.category_path:
            query = retrieval_core.apply_category_filter(
                query, payload.category_path, payload.include_subcategories
            )
        candidates = query.all()

    candidate_count = len(candidates)
    if candidate_count == 0:
        raise ValueError(
            f"No documents found"
            + (f" in category: {payload.category_path}" if payload.category_path else "")
            + (" (including subcategories)" if payload.include_subcategories else "")
        )

    retrieval_trace.append({
        "action": "load_candidates",
        "detail": f"candidate_count={candidate_count}",
        "latency_ms": int((time.perf_counter() - t0) * 1000),
    })

    # Step 2: 预筛
    t0 = time.perf_counter()
    prefilter_applied = False
    if len(candidates) > PREFILTER_LIMIT:
        candidates = _lightweight_prefilter(payload.question, candidates)
        prefilter_applied = True
    retrieval_trace.append({
        "action": "prefilter",
        "detail": f"applied={prefilter_applied} post_count={len(candidates)}",
        "latency_ms": int((time.perf_counter() - t0) * 1000),
    })

    # Step 3: LLM 选 top-k
    t0 = time.perf_counter()
    selected = _select_top_k_documents(
        payload.question, candidates, top_k, model, timeout=settings.llm_timeout_seconds
    )
    retrieval_trace.append({
        "action": "select_top_k",
        "detail": f"selected={len(selected)}",
        "latency_ms": int((time.perf_counter() - t0) * 1000),
    })

    # Step 4: 并行提取证据
    per_doc_traces: list[dict[str, Any]] = []
    results_map: dict[str, dict[str, Any]] = {}
    max_workers = min(MULTI_SEARCH_CONCURRENCY, max(1, len(selected)))

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_doc = {
            executor.submit(
                retrieval_core.extract_document_evidence,
                doc, payload.question, model,
                timeout=settings.llm_timeout_seconds,
                cache_enabled=settings.search_cache_enabled,
                cache_prompt_version=settings.search_cache_prompt_version,
            ): (i, doc)
            for i, doc in enumerate(selected)
        }
        for future in as_completed(future_to_doc):
            i, doc = future_to_doc[future]
            try:
                result = future.result()
                if result is not None:
                    results_map[doc.app_doc_id] = result
                    per_doc_traces.append({
                        "rank": i + 1,
                        "action": "per_doc_search",
                        "detail": (
                            f"doc={doc.doc_name} pages={result.get('pages', '?')} "
                            f"cache={result.get('cache_status', 'unknown')}"
                        ),
                        "status": "ok",
                    })
                else:
                    per_doc_traces.append({
                        "rank": i + 1,
                        "action": "per_doc_search",
                        "detail": f"doc={doc.doc_name} pages=N/A (failed)",
                        "status": "failed",
                    })
            except Exception as e:
                logger.warning("Parallel search failed for %s: %s", doc.doc_name, e)
                per_doc_traces.append({
                    "rank": i + 1,
                    "action": "per_doc_search",
                    "detail": f"doc={doc.doc_name} pages=N/A (exception: {e})",
                    "status": "error",
                })

    # 按 LLM 选文档顺序重排
    results_raw: list[dict[str, Any]] = []
    for i, doc in enumerate(selected):
        r = results_map.get(doc.app_doc_id)
        if r is not None:
            r["rank"] = i + 1
            r.pop("cache_status", None)
            r.pop("pageindex_doc_id", None)
            r.pop("trace", None)
            results_raw.append(r)

    if not results_raw:
        raise RuntimeError("All selected documents failed during page selection or content fetch")

    per_doc_traces.sort(key=lambda t: t.get("rank", 999))
    retrieval_trace.extend(per_doc_traces)

    latency_ms = int((time.perf_counter() - started) * 1000)

    if latency_ms > settings.slow_search_threshold_ms:
        logger.warning(
            "Slow multi-search: %dms, question=%s, candidates=%d, searched=%d",
            latency_ms, payload.question[:50], candidate_count, len(results_raw),
        )

    return MultiSearchResponse(
        question=payload.question,
        scope=MultiSearchScope(
            category_path=payload.category_path or "",
            candidate_count=candidate_count,
            searched_count=len(results_raw),
        ),
        results=[MultiSearchSnippet(**r) for r in results_raw],
        retrieval_trace=retrieval_trace,
        latency_ms=latency_ms,
        model=model,
    )
