"""Search service — 纯检索，只返回相关文档片段，不生成答案。

职责边界：
- PageIndex 库：索引文档、返回结构树、返回原文
- 本模块：匹配文档 + 选页 + 取原文 + 找章节标题
- 上层 Agent：拿到原文后自行决定如何回答

共享函数（ask_service 也使用）：
- pick_pages()
- find_covering_section()
"""
from __future__ import annotations

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from json_repair import repair_json
from litellm import completion

from app.core.settings import get_settings
from sqlalchemy import or_

from app.db import session_scope
from app.models import DocumentRecord
from app.schemas import SearchRequest, SearchResponse
from services.pageindex_service import get_document_structure, get_page_content
from services.search_cache_service import lookup_cache, write_cache

logger = logging.getLogger(__name__)


PAGE_PATTERN = re.compile(r"\b\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*\b")

# P2 常量
PREFILTER_LIMIT = 40
TOP_K_MAX = 10
MULTI_SEARCH_CONCURRENCY = 4


# ---------------------------------------------------------------------------
# 共享函数（ask_service 也使用）
# ---------------------------------------------------------------------------


def find_covering_section(structure: list[dict[str, Any]], start_page: int, end_page: int) -> str:
    """根据页码范围找到覆盖该范围的最小章节标题。"""
    best_title = ""
    best_span = None

    def visit(nodes: list[dict[str, Any]]) -> None:
        nonlocal best_title, best_span
        for node in nodes:
            # PDF 文档使用 start_index/end_index
            node_start = node.get("start_index")
            node_end = node.get("end_index")
            # MD 文档使用 line_num
            if node_start is None and node_end is None:
                line_num = node.get("line_num")
                if isinstance(line_num, int):
                    node_start = line_num
                    node_end = line_num
            if isinstance(node_start, int) and isinstance(node_end, int):
                if node_start <= start_page and node_end >= end_page:
                    span = node_end - node_start
                    if best_span is None or span < best_span:
                        best_span = span
                        best_title = node.get("title", "")
            children = node.get("nodes") or []
            if children:
                visit(children)

    visit(structure)
    return best_title


def pick_pages(question: str, structure: list[dict[str, Any]], model: str, timeout: int = 30) -> tuple[str, str]:
    """LLM 从文档结构树中选择相关页码。

    Returns:
        (选中页码, 选页理由)
    """
    prompt = f"""你是文档检索规划助手。

给定一个问题和文档结构树，请只选择最小且最可能相关的页码范围。
如果结构节点包含 start_index/end_index，输出 PDF 页码范围。
如果结构节点包含 line_num，说明这是 Markdown/Word 转 Markdown 文档；line_num 是标题所在行号，不是自然页码。此时必须输出相关节点的 line_num 或覆盖相关节点的 line_num 范围，不要编造页码。
输出必须是 JSON，对象格式如下：
{{"pages":"18-19","reason":"为什么选这些页"}}

如果无法判断，也必须尽量给出最有可能的最小页码范围。

问题：
{question}

文档结构树：
{json.dumps(structure, ensure_ascii=False)}
"""

    response = completion(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        temperature=0,
        timeout=timeout,
    )
    content = response.choices[0].message.content or ""

    try:
        payload = repair_json(content, return_objects=True)
        if isinstance(payload, dict) and payload.get("pages"):
            return str(payload["pages"]), str(payload.get("reason", ""))
    except Exception:
        pass

    match = PAGE_PATTERN.search(content)
    if match:
        return match.group(0), "fallback regex extraction"

    for node in structure:
        # PDF 文档使用 start_index/end_index
        if isinstance(node.get("start_index"), int) and isinstance(node.get("end_index"), int):
            return f"{node['start_index']}-{node['end_index']}", "fallback first top-level node"
        # MD 文档使用 line_num
        if isinstance(node.get("line_num"), int):
            return str(node['line_num']), "fallback first top-level node (line_num)"
    raise ValueError("No usable page range could be inferred from structure.")


# ---------------------------------------------------------------------------
# 分类过滤辅助
# ---------------------------------------------------------------------------


def _apply_category_filter(query, category_path: str, include_subcategories: bool = False):
    """安全边界匹配：精确 OR LIKE 'prefix/%'。禁止 LIKE 'prefix%'。"""
    if not category_path:
        return query
    if include_subcategories:
        return query.filter(
            or_(
                DocumentRecord.category_path == category_path,
                DocumentRecord.category_path.like(f"{category_path}/%"),
            )
        )
    return query.filter(DocumentRecord.category_path == category_path)


# ---------------------------------------------------------------------------
# 文档匹配（多文档场景）
# ---------------------------------------------------------------------------


def match_document(
    question: str,
    model: str,
    timeout: int = 30,
    category_path: str | None = None,
    include_subcategories: bool = False,
) -> tuple[str, str]:
    """从多个文档中匹配最相关的文档。

    Returns:
        (app_doc_id, doc_name)
    """
    with session_scope() as session:
        query = session.query(DocumentRecord)
        if category_path:
            query = _apply_category_filter(query, category_path, include_subcategories)
        rows = query.all()
        if not rows:
            if category_path:
                raise ValueError(
                    f"No documents found in category: {category_path}"
                    + (" (including subcategories)" if include_subcategories else "")
                )
            raise ValueError("No documents available in the database.")

        doc_list = [(row.app_doc_id, row.doc_name) for row in rows]

    # 只有一个文档，直接返回
    if len(doc_list) == 1:
        return doc_list[0][0], doc_list[0][1]

    # 多个文档，用 LLM 选择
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

    # 提取序号
    match = re.search(r"\d+", content)
    if match:
        idx = int(match.group(0)) - 1
        if 0 <= idx < len(doc_list):
            return doc_list[idx][0], doc_list[idx][1]

    # fallback：返回第一个文档
    return doc_list[0][0], doc_list[0][1]


def _normalize_pages(pages: str) -> str:
    """Normalize and validate a PageIndex pages string."""
    normalized = re.sub(r"\s+", "", pages or "")
    if not PAGE_PATTERN.fullmatch(normalized):
        raise ValueError(f"Invalid pages returned by selector: {pages!r}")
    return normalized


def _page_numbers(pages: str) -> list[int]:
    nums: list[int] = []
    for part in pages.split(","):
        if "-" in part:
            start, end = part.split("-", 1)
            nums.extend(range(int(start), int(end) + 1))
        else:
            nums.append(int(part))
    return sorted(set(nums))


def _iter_nodes(structure: list[dict[str, Any]]):
    for node in structure:
        yield node
        children = node.get("nodes") or []
        if children:
            yield from _iter_nodes(children)


def _fallback_markdown_pages(structure: list[dict[str, Any]], pages: str) -> str | None:
    """Pick a nearby markdown heading line when selected line range has no node."""
    line_nums = sorted(
        {
            node["line_num"]
            for node in _iter_nodes(structure)
            if isinstance(node.get("line_num"), int)
        }
    )
    if not line_nums:
        return None

    selected_nums = _page_numbers(pages)
    if any(line_num in selected_nums for line_num in line_nums):
        return None

    target = selected_nums[0]
    after = [line_num for line_num in line_nums if line_num >= target]
    if after:
        return str(after[0])
    return str(line_nums[-1])


def _extract_content(raw_content: str) -> str:
    """Extract text content from PageIndex get_page_content JSON."""
    try:
        pages_data = json.loads(raw_content)
    except (json.JSONDecodeError, TypeError):
        return raw_content

    if isinstance(pages_data, dict):
        if pages_data.get("error"):
            raise ValueError(str(pages_data["error"]))
        return json.dumps(pages_data, ensure_ascii=False)

    if isinstance(pages_data, list):
        chunks = []
        for item in pages_data:
            if isinstance(item, dict):
                chunks.append(str(item.get("content", "")))
        return "\n\n".join(chunks)

    return str(pages_data)


# ---------------------------------------------------------------------------
# 主检索逻辑
# ---------------------------------------------------------------------------


def search_document(payload: SearchRequest) -> SearchResponse:
    """纯检索：匹配文档 + 选页 + 取原文 + 找章节。

    集成搜索缓存：
    - 命中缓存：跳过 pick_pages()，直接取原文
    - 未命中：调用 pick_pages() → 写入缓存 → 取原文
    - 缓存写入放在确认取原文成功之后
    """
    settings = get_settings()
    model = payload.model or settings.select_model

    started = time.perf_counter()
    retrieval_trace: list[dict[str, Any]] = []

    # Step 1: 匹配文档（如果未指定 app_doc_id）
    t0 = time.perf_counter()
    if payload.app_doc_id:
        # 传了 app_doc_id 按指定文档查，category_path 不生效
        app_doc_id = payload.app_doc_id
        with session_scope() as session:
            row = session.query(DocumentRecord).filter(
                DocumentRecord.app_doc_id == app_doc_id
            ).one_or_none()
            if row is None:
                raise ValueError(f"Document not found: {app_doc_id}")
            doc_name = row.doc_name
            document_version = row.version or "1.0"
        retrieval_trace.append({
            "step": 1, "action": "resolve_document",
            "detail": f"指定文档: {doc_name}",
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        })
    else:
        # 仅在未传 app_doc_id 时应用分类过滤
        app_doc_id, doc_name = match_document(
            payload.question,
            model,
            timeout=settings.llm_timeout_seconds,
            category_path=payload.category_path,
            include_subcategories=payload.include_subcategories,
        )
        document_version = "1.0"
        detail = f"自动匹配: {doc_name}"
        if payload.category_path:
            detail += f" (category: {payload.category_path})"
        retrieval_trace.append({
            "step": 1, "action": "match_document",
            "detail": detail,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        })

    # Step 2: 获取文档结构
    t0 = time.perf_counter()
    pageindex_doc_id = None
    with session_scope() as session:
        row = session.query(DocumentRecord).filter(
            DocumentRecord.app_doc_id == app_doc_id
        ).one_or_none()
        if row is None:
            raise ValueError(f"Document not found: {app_doc_id}")
        pageindex_doc_id = row.pageindex_doc_id
        if document_version == "1.0":
            document_version = row.version or "1.0"

    structure = get_document_structure(pageindex_doc_id)
    retrieval_trace.append({
        "step": 2, "action": "load_structure",
        "detail": "读取文档结构树",
        "latency_ms": int((time.perf_counter() - t0) * 1000),
    })

    # Step 3: 查缓存 / 选页
    t0 = time.perf_counter()
    cache_hit = False
    cached_decision = lookup_cache(
        app_doc_id=app_doc_id,
        pageindex_doc_id=pageindex_doc_id,
        document_version=document_version,
        model=model,
        question=payload.question,
    )

    if cached_decision is not None:
        # 缓存命中：跳过 pick_pages()
        try:
            selected_pages = _normalize_pages(str(cached_decision.get("pages", "")))
            cache_hit = True
            select_reason = str(cached_decision.get("select_reason", ""))
            section_from_cache = str(cached_decision.get("section", ""))
            retrieval_trace.append({
                "step": 3, "action": "cache_lookup",
                "detail": "cache_hit",
                "latency_ms": int((time.perf_counter() - t0) * 1000),
            })
        except ValueError:
            cached_decision = None

    if cached_decision is None:
        retrieval_trace.append({
            "step": 3, "action": "cache_lookup",
            "detail": "cache_miss",
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        })

        t0 = time.perf_counter()
        selected_pages, select_reason = pick_pages(
            payload.question, structure, model, timeout=settings.llm_timeout_seconds
        )
        selected_pages = _normalize_pages(selected_pages)
        section_from_cache = ""
        retrieval_trace.append({
            "step": 4, "action": "select_pages",
            "detail": f"{selected_pages} | {select_reason}",
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        })

    # Step 5: 取原文并解析为纯文本
    t0 = time.perf_counter()
    raw_content = get_page_content(pageindex_doc_id, selected_pages)
    content = _extract_content(raw_content)
    if not content.strip():
        fallback_pages = _fallback_markdown_pages(structure, selected_pages)
        if fallback_pages:
            fallback_raw_content = get_page_content(pageindex_doc_id, fallback_pages)
            fallback_content = _extract_content(fallback_raw_content)
            if fallback_content.strip():
                retrieval_trace.append({
                    "step": 5, "action": "fallback_content",
                    "detail": f"{selected_pages} -> {fallback_pages}",
                    "latency_ms": 0,
                })
                selected_pages = fallback_pages
                content = fallback_content
                select_reason = f"{select_reason} | fallback to nearest markdown heading"
    retrieval_trace.append({
        "step": 5, "action": "fetch_content",
        "detail": f"读取第{selected_pages}页",
        "latency_ms": int((time.perf_counter() - t0) * 1000),
    })

    # 找章节标题
    if cache_hit and section_from_cache:
        section = section_from_cache
    else:
        try:
            page_start = int(selected_pages.split("-")[0].split(",")[0])
            page_end = int(selected_pages.split("-")[-1].split(",")[-1])
            section = find_covering_section(structure, page_start, page_end)
        except (ValueError, IndexError):
            section = ""

    # 缓存写入：只在未命中且所有步骤成功后写入
    if not cache_hit and settings.search_cache_enabled and content.strip():
        try:
            write_cache(
                app_doc_id=app_doc_id,
                pageindex_doc_id=pageindex_doc_id,
                document_version=document_version,
                model=model,
                question=payload.question,
                decision={
                    "pages": selected_pages,
                    "section": section,
                    "select_reason": select_reason,
                },
            )
        except Exception as e:
            # 缓存写入失败不影响主流程
            logger.warning("Failed to write search cache: %s", e)

    latency_ms = int((time.perf_counter() - started) * 1000)

    # 慢搜索日志
    if latency_ms > settings.slow_search_threshold_ms:
        logger.warning(
            "Slow search: %dms, doc=%s, question=%s",
            latency_ms, app_doc_id, payload.question[:50],
        )

    return SearchResponse(
        app_doc_id=app_doc_id,
        doc_name=doc_name,
        question=payload.question,
        pages=selected_pages,
        section=section,
        content=content,
        select_reason=select_reason,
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
    """轻量关键词预筛：用问题中的中文字符 n-gram 对文档名、分类、标签打分。

    目标只是把候选压到可控范围，不是做完整 BM25。
    """
    if len(candidates) <= limit:
        return candidates

    # 提取问题关键词（2-gram 中文字符）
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
            (doc.doc_name or "")
            + " "
            + (doc.category_path or "")
            + " "
            + (doc.tags_json or "")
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
    """LLM 从候选列表中按相关性降序选出 top-k 文档。

    prompt 明确要求降序输出，返回顺序就是 rank。
    """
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

    # 解析序号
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


def _search_one_doc(
    doc: DocumentRecord,
    question: str,
    model: str,
    settings,
) -> dict[str, Any] | None:
    """对单个文档执行选页 + 取原文。复用 P0 搜索缓存。

    Returns:
        结果 dict 或 None（失败时）。
    """
    try:
        structure = get_document_structure(doc.pageindex_doc_id)
    except Exception as e:
        logger.warning("Failed to load structure for %s: %s", doc.app_doc_id, e)
        return None

    # 查缓存
    cache_hit = False
    section_from_cache = ""
    pages = ""
    reason = ""
    document_version = doc.version or "1.0"

    if settings.search_cache_enabled:
        cached_decision = lookup_cache(
            app_doc_id=doc.app_doc_id,
            pageindex_doc_id=doc.pageindex_doc_id,
            document_version=document_version,
            model=model,
            question=question,
        )
        if cached_decision is not None:
            try:
                pages = _normalize_pages(str(cached_decision.get("pages", "")))
                cache_hit = True
                reason = str(cached_decision.get("select_reason", ""))
                section_from_cache = str(cached_decision.get("section", ""))
            except ValueError:
                pass

    if not cache_hit:
        try:
            pages, reason = pick_pages(question, structure, model, timeout=settings.llm_timeout_seconds)
            pages = _normalize_pages(pages)
        except Exception as e:
            logger.warning("pick_pages failed for %s: %s", doc.app_doc_id, e)
            return None

    try:
        raw_content = get_page_content(doc.pageindex_doc_id, pages)
        content = _extract_content(raw_content)
        if not content.strip():
            fallback_pages = _fallback_markdown_pages(structure, pages)
            if fallback_pages:
                raw_content = get_page_content(doc.pageindex_doc_id, fallback_pages)
                content = _extract_content(raw_content)
                if content.strip():
                    pages = fallback_pages
                    reason = f"{reason} | fallback to nearest markdown heading"
    except Exception as e:
        logger.warning("get_page_content failed for %s: %s", doc.app_doc_id, e)
        return None

    try:
        page_start = int(pages.split("-")[0].split(",")[0])
        page_end = int(pages.split("-")[-1].split(",")[-1])
        section = section_from_cache if cache_hit else find_covering_section(structure, page_start, page_end)
    except (ValueError, IndexError):
        section = section_from_cache or ""

    # 缓存写入
    if not cache_hit and settings.search_cache_enabled and content.strip():
        try:
            write_cache(
                app_doc_id=doc.app_doc_id,
                pageindex_doc_id=doc.pageindex_doc_id,
                document_version=document_version,
                model=model,
                question=question,
                decision={
                    "pages": pages,
                    "section": section,
                    "select_reason": reason,
                },
            )
        except Exception as e:
            logger.warning("Failed to write search cache: %s", e)

    return {
        "app_doc_id": doc.app_doc_id,
        "doc_name": doc.doc_name or "",
        "category_path": doc.category_path or "",
        "pages": pages,
        "section": section,
        "content": content,
        "select_reason": reason,
        "_cache_status": "hit" if cache_hit else "miss",
    }


def multi_search_document(payload) -> "MultiSearchResponse":
    """多文档检索：过滤候选 → 预筛 → LLM 选 top-k → 逐文档选页 → 组装结果。"""
    from app.schemas import MultiSearchResponse, MultiSearchScope, MultiSearchSnippet

    settings = get_settings()
    model = payload.model or settings.select_model
    top_k = min(max(payload.top_k_documents, 1), TOP_K_MAX)

    started = time.perf_counter()
    retrieval_trace: list[dict[str, Any]] = []

    # Step 1: 查候选文档
    t0 = time.perf_counter()
    with session_scope() as session:
        query = session.query(DocumentRecord)
        if payload.category_path:
            query = _apply_category_filter(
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

    # Step 2: 候选太多时轻量预筛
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

    # Step 3: LLM 选 top-k 文档
    t0 = time.perf_counter()
    selected = _select_top_k_documents(
        payload.question, candidates, top_k, model, timeout=settings.llm_timeout_seconds
    )
    retrieval_trace.append({
        "action": "select_top_k",
        "detail": f"selected={len(selected)}",
        "latency_ms": int((time.perf_counter() - t0) * 1000),
    })

    # Step 4: 并行逐文档选页
    # 使用 ThreadPoolExecutor 并行执行，结果按 LLM 选文档顺序重排
    per_doc_traces: list[dict[str, Any]] = []
    results_map: dict[str, dict[str, Any]] = {}  # app_doc_id → result
    max_workers = min(MULTI_SEARCH_CONCURRENCY, max(1, len(selected)))

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_doc = {
            executor.submit(
                _search_one_doc, doc, payload.question, model, settings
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
                            f"cache={result.get('_cache_status', 'unknown')}"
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

    # 按 LLM 选文档顺序重排结果
    results_raw: list[dict[str, Any]] = []
    for i, doc in enumerate(selected):
        r = results_map.get(doc.app_doc_id)
        if r is not None:
            r["rank"] = i + 1
            r.pop("_cache_status", None)
            results_raw.append(r)

    if not results_raw:
        raise RuntimeError("All selected documents failed during page selection or content fetch")

    # trace 按原始顺序排列
    per_doc_traces.sort(key=lambda t: t.get("rank", 999))
    retrieval_trace.extend(per_doc_traces)

    latency_ms = int((time.perf_counter() - started) * 1000)

    # 慢搜索日志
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
