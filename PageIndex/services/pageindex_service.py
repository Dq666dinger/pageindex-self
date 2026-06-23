from __future__ import annotations

import json
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any

from app.core.settings import get_settings

logger = logging.getLogger(__name__)

_INDEX_LOCK = threading.Lock()
_CLIENT = None


def _ensure_pageindex_import() -> None:
    settings = get_settings()
    upstream_path = settings.pageindex_upstream_path
    if not upstream_path.exists():
        raise FileNotFoundError(f"PageIndex upstream path not found: {upstream_path}")
    if str(upstream_path) not in sys.path:
        sys.path.insert(0, str(upstream_path))


def configure_env() -> None:
    """Set OPENAI_API_KEY / OPENAI_API_BASE from unified config so litellm picks them up."""
    settings = get_settings()
    # litellm 要求 OPENAI_API_KEY 非空，内网无认证时用占位值
    os.environ["OPENAI_API_KEY"] = settings.api_key or "sk-no-key-needed"
    if settings.api_base:
        # 去掉末尾的 /chat/completions，litellm 会自动补
        base = settings.api_base.rstrip("/")
        if base.endswith("/chat/completions"):
            base = base[: -len("/chat/completions")]
        os.environ["OPENAI_API_BASE"] = base
        os.environ["OPENAI_BASE_URL"] = base


def get_client():
    global _CLIENT
    if _CLIENT is None:
        _ensure_pageindex_import()
        configure_env()
        from pageindex import PageIndexClient

        settings = get_settings()
        settings.pageindex_workspace_path.mkdir(parents=True, exist_ok=True)
        _CLIENT = PageIndexClient(
            workspace=str(settings.pageindex_workspace_path),
            model=settings.index_model,           # 建索引用 index_model
            retrieve_model=settings.select_model,  # 搜索选页用 select_model
        )
        logger.info(
            "PageIndexClient initialized: index_model=%s, select_model=%s",
            settings.index_model,
            settings.select_model,
        )
    return _CLIENT


def index_document(file_path: Path) -> str:
    """Index a document through PageIndex SDK.

    Uses _INDEX_LOCK to protect workspace _meta.json from concurrent writes.
    P0 限制：Uvicorn 只允许单 worker 运行，多 worker 时进程内锁无效。
    """
    client = get_client()
    with _INDEX_LOCK:
        return client.index(str(file_path))


def get_document_metadata(pageindex_doc_id: str) -> dict[str, Any]:
    client = get_client()
    return json.loads(client.get_document(pageindex_doc_id))


def get_document_structure(pageindex_doc_id: str) -> list[dict[str, Any]]:
    client = get_client()
    return json.loads(client.get_document_structure(pageindex_doc_id))


def get_page_content(pageindex_doc_id: str, pages: str) -> str:
    client = get_client()
    return client.get_page_content(pageindex_doc_id, pages)
