"""检索公共内核 — 可复用的检索原子能力。

职责边界：
- 只放稳定公共逻辑：过滤、页码规范化、结构遍历、内容提取、选页、证据提取。
- 不放 top-k 编排逻辑（_lightweight_prefilter / _select_top_k_documents / multi_search_document）。
- 不放 /search 整体编排（search_document / match_document）。
- 不依赖 FastAPI。
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from json_repair import repair_json
from litellm import completion
from sqlalchemy import or_

from app.models import DocumentRecord
from services.pageindex_service import get_document_structure, get_page_content
from services.search_cache_service import lookup_cache, write_cache

logger = logging.getLogger(__name__)

PAGE_PATTERN = re.compile(r"\b\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*\b")


# ---------------------------------------------------------------------------
# 过滤
# ---------------------------------------------------------------------------


def apply_searchable_filter(query):
    """只返回 status=completed 的文档（白名单）。不用 != 'disabled'。"""
    return query.filter(DocumentRecord.status == "completed")


def apply_category_filter(query, category_path: str, include_subcategories: bool = False):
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
# 页码处理
# ---------------------------------------------------------------------------


def normalize_pages(pages: str) -> str:
    """Normalize and validate a PageIndex pages string."""
    normalized = re.sub(r"\s+", "", pages or "")
    if not PAGE_PATTERN.fullmatch(normalized):
        raise ValueError(f"Invalid pages returned by selector: {pages!r}")
    return normalized


def page_numbers(pages: str) -> list[int]:
    """Parse pages string into sorted int list."""
    nums: list[int] = []
    for part in pages.split(","):
        if "-" in part:
            start, end = part.split("-", 1)
            nums.extend(range(int(start), int(end) + 1))
        else:
            nums.append(int(part))
    return sorted(set(nums))


# ---------------------------------------------------------------------------
# 结构遍历
# ---------------------------------------------------------------------------


def iter_nodes(structure: list[dict[str, Any]]):
    """深度优先遍历结构树所有节点。"""
    for node in structure:
        yield node
        children = node.get("nodes") or node.get("children") or []
        if children:
            yield from iter_nodes(children)


# ---------------------------------------------------------------------------
# 内容提取
# ---------------------------------------------------------------------------


def extract_content(raw_content: str) -> str:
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
# Markdown 行号兜底
# ---------------------------------------------------------------------------


def fallback_markdown_pages(structure: list[dict[str, Any]], pages: str) -> str | None:
    """当选中行号范围没有节点时，回退到最近的标题行。"""
    line_nums = sorted(
        {
            node["line_num"]
            for node in iter_nodes(structure)
            if isinstance(node.get("line_num"), int)
        }
    )
    if not line_nums:
        return None

    selected_nums = page_numbers(pages)
    if any(line_num in selected_nums for line_num in line_nums):
        return None

    target = selected_nums[0]
    after = [ln for ln in line_nums if ln >= target]
    if after:
        return str(after[0])
    return str(line_nums[-1])


# ---------------------------------------------------------------------------
# 章节定位
# ---------------------------------------------------------------------------


def find_covering_section(structure: list[dict[str, Any]], start_page: int, end_page: int) -> str:
    """根据页码范围找到覆盖该范围的最小章节标题。"""
    best_title = ""
    best_span = None

    for node in iter_nodes(structure):
        node_start = node.get("start_index")
        node_end = node.get("end_index")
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

    return best_title


# ---------------------------------------------------------------------------
# LLM 选页
# ---------------------------------------------------------------------------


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
        if isinstance(node.get("start_index"), int) and isinstance(node.get("end_index"), int):
            return f"{node['start_index']}-{node['end_index']}", "fallback first top-level node"
        if isinstance(node.get("line_num"), int):
            return str(node['line_num']), "fallback first top-level node (line_num)"
    raise ValueError("No usable page range could be inferred from structure.")


# ---------------------------------------------------------------------------
# 统一证据提取
# ---------------------------------------------------------------------------


def extract_document_evidence(
    doc: DocumentRecord,
    question: str,
    model: str,
    *,
    timeout: int = 30,
    cache_enabled: bool = True,
    cache_prompt_version: str = "search-v1",
) -> dict[str, Any]:
    """统一证据提取：读结构树 → 查缓存/选页 → 取原文 → 找章节。

    这是 /search、/search/multi、/ask 的共享证据提取入口。

    Returns:
        {
            "app_doc_id", "pageindex_doc_id", "doc_name", "category_path",
            "pages", "section", "content", "select_reason",
            "cache_status": "hit"|"miss",
            "trace": [...],
        }
    """
    trace: list[dict[str, Any]] = []
    document_version = doc.version or "1.0"

    # 1. 读结构树
    structure = get_document_structure(doc.pageindex_doc_id)

    # 2. 查缓存
    cache_hit = False
    section_from_cache = ""
    pages = ""
    reason = ""

    if cache_enabled:
        cached = lookup_cache(
            app_doc_id=doc.app_doc_id,
            pageindex_doc_id=doc.pageindex_doc_id,
            document_version=document_version,
            model=model,
            question=question,
        )
        if cached is not None:
            try:
                pages = normalize_pages(str(cached.get("pages", "")))
                cache_hit = True
                reason = str(cached.get("select_reason", ""))
                section_from_cache = str(cached.get("section", ""))
            except ValueError:
                pass

    # 3. 缓存未命中 → LLM 选页
    if not cache_hit:
        pages, reason = pick_pages(question, structure, model, timeout=timeout)
        pages = normalize_pages(pages)

    # 4. 取原文
    raw_content = get_page_content(doc.pageindex_doc_id, pages)
    content = extract_content(raw_content)
    if not content.strip():
        fallback_pages = fallback_markdown_pages(structure, pages)
        if fallback_pages:
            fallback_raw = get_page_content(doc.pageindex_doc_id, fallback_pages)
            fallback_content = extract_content(fallback_raw)
            if fallback_content.strip():
                pages = fallback_pages
                content = fallback_content
                reason = f"{reason} | fallback to nearest markdown heading"

    # 5. 找章节标题
    try:
        page_start = int(pages.split("-")[0].split(",")[0])
        page_end = int(pages.split("-")[-1].split(",")[-1])
        section = section_from_cache if cache_hit else find_covering_section(structure, page_start, page_end)
    except (ValueError, IndexError):
        section = section_from_cache or ""

    # 6. 写缓存
    if not cache_hit and cache_enabled and content.strip():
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
        "pageindex_doc_id": doc.pageindex_doc_id,
        "doc_name": doc.doc_name or "",
        "category_path": doc.category_path or "",
        "pages": pages,
        "section": section,
        "content": content,
        "select_reason": reason,
        "cache_status": "hit" if cache_hit else "miss",
        "trace": trace,
    }
