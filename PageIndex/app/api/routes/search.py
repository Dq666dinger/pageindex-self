"""Search endpoint — 纯检索 + 多文档检索。"""
from __future__ import annotations

import logging
import traceback

from fastapi import APIRouter, HTTPException

from app.schemas import MultiSearchRequest, MultiSearchResponse, SearchRequest, SearchResponse
from services.search_service import multi_search_document, search_document

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/search", tags=["search"])


@router.post("", response_model=SearchResponse)
def search(payload: SearchRequest) -> SearchResponse:
    """纯检索接口 — 根据问题返回相关文档片段，不生成答案。

    适用于上层 Agent 调用：Agent 拿到原文后自行决定如何回答。
    支持可选 category_path + include_subcategories 过滤（仅在未传 app_doc_id 时生效）。
    """
    try:
        return search_document(payload)
    except ValueError as e:
        logger.warning(f"Search validation error: {e}")
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"Search failed: {type(e).__name__}: {e}")
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {str(e)}")


# ---------------------------------------------------------------------------
# 多文档检索
# ---------------------------------------------------------------------------


@router.post("/multi", response_model=MultiSearchResponse)
def search_multi(payload: MultiSearchRequest) -> MultiSearchResponse:
    """多文档检索 — 返回 top-k 个最相关文档片段。

    每个文档返回 1 个最相关片段，结果按相关性降序排列。
    支持按分类范围过滤，候选过多时自动预筛。
    """
    try:
        return multi_search_document(payload)
    except ValueError as e:
        logger.warning(f"Multi-search validation error: {e}")
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error(f"Multi-search failed: {type(e).__name__}: {e}")
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {str(e)}")
