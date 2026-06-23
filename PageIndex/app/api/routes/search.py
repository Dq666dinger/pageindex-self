"""Search endpoint — 纯检索，返回文档原文片段。"""
from __future__ import annotations

import logging
import traceback

from fastapi import APIRouter, HTTPException

from app.schemas import SearchRequest, SearchResponse
from services.search_service import search_document

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/search", tags=["search"])


@router.post("", response_model=SearchResponse)
def search(payload: SearchRequest) -> SearchResponse:
    """纯检索接口 — 根据问题返回相关文档片段，不生成答案。

    适用于上层 Agent 调用：Agent 拿到原文后自行决定如何回答。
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
