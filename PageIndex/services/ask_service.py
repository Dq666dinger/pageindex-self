"""Ask service — 调试/演示问答接口。

定位：调试、演示、回归验证。不是主线接口。
选页使用 select_model，回答生成使用 qa_model。
复用 retrieval_core 提取证据。
"""
from __future__ import annotations

import time

from litellm import completion

from app.core.settings import get_settings
from app.db import session_scope
from app.models import DocumentRecord
from app.schemas import AskRequest, AskResponse
from services import retrieval_core
from services.audit_service import write_audit


def _answer_from_evidence(question: str, evidence: str, pages: str, model: str, timeout: int = 30) -> str:
    prompt = f"""你是公安内网知识库问答助手。

只能基于给定证据回答，不要自行补充未在证据中出现的事实。
如果证据不足，直接说明"证据不足，无法确认"。
回答末尾必须附上证据页标记，格式为：[证据页: {pages}]

问题：
{question}

证据：
{evidence}
"""
    response = completion(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        temperature=0,
        timeout=timeout,
    )
    return response.choices[0].message.content or ""


def ask_document(payload: AskRequest) -> AskResponse:
    """问答：select_model 选页 → retrieval_core 提取证据 → qa_model 生成答案。"""
    settings = get_settings()
    select_model = payload.model or settings.select_model
    qa_model = payload.model or settings.qa_model

    with session_scope() as session:
        row = session.query(DocumentRecord).filter(
            DocumentRecord.app_doc_id == payload.app_doc_id
        ).one_or_none()
        if row is None:
            raise ValueError(f"Document not found: {payload.app_doc_id}")
        if row.status != "completed":
            raise ValueError("Document is disabled and cannot be used for Q&A")

        pageindex_doc_id = row.pageindex_doc_id
        doc_name = row.doc_name

        started = time.perf_counter()

        # 调 retrieval_core 提取证据（用 select_model 选页）
        evidence_result = retrieval_core.extract_document_evidence(
            doc=row,
            question=payload.question,
            model=select_model,
            timeout=settings.llm_timeout_seconds,
            cache_enabled=settings.search_cache_enabled,
            cache_prompt_version=settings.search_cache_prompt_version,
        )

        # 用 qa_model 生成答案
        answer = _answer_from_evidence(
            payload.question,
            evidence_result["content"],
            evidence_result["pages"],
            qa_model,
            timeout=settings.llm_timeout_seconds,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)

    selected_pages = evidence_result["pages"]
    section = evidence_result["section"]

    citations = [
        {
            "app_doc_id": payload.app_doc_id,
            "pageindex_doc_id": pageindex_doc_id,
            "doc_name": doc_name,
            "pages": selected_pages,
            "section": section,
        }
    ]
    retrieval_trace = [
        {"step": 1, "action": "extract_evidence", "detail": f"pages={selected_pages} cache={evidence_result['cache_status']}"},
        {"step": 2, "action": "generate_answer", "detail": f"model={qa_model}"},
    ]

    write_audit(
        session_id=payload.session_id,
        app_doc_id=payload.app_doc_id,
        question=payload.question,
        selected_pages=selected_pages,
        citations=citations,
        retrieval_trace=retrieval_trace,
        answer=answer,
        latency_ms=latency_ms,
        model=qa_model,
    )

    return AskResponse(
        session_id=payload.session_id,
        app_doc_id=payload.app_doc_id,
        answer=answer,
        selected_pages=selected_pages,
        citations=citations,
        retrieval_trace=retrieval_trace if payload.return_retrieval_trace else [],
        latency_ms=latency_ms,
        model=qa_model,
    )
