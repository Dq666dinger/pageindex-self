from __future__ import annotations

import time
from typing import Any

from litellm import completion

from app.core.settings import get_settings
from app.db import session_scope
from app.models import DocumentRecord
from app.schemas import AskRequest, AskResponse
from services.audit_service import write_audit
from services.pageindex_service import get_document_structure, get_page_content
from services.search_service import find_covering_section, pick_pages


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
    settings = get_settings()
    model = payload.model or settings.qa_model

    with session_scope() as session:
        row = session.query(DocumentRecord).filter(DocumentRecord.app_doc_id == payload.app_doc_id).one_or_none()
        if row is None:
            raise ValueError(f"Document not found: {payload.app_doc_id}")

        # Save attributes before session closes
        pageindex_doc_id = row.pageindex_doc_id
        doc_name = row.doc_name

        started = time.perf_counter()
        structure = get_document_structure(pageindex_doc_id)
        selected_pages, select_reason = pick_pages(
            payload.question, structure, model, timeout=settings.llm_timeout_seconds
        )
        evidence = get_page_content(pageindex_doc_id, selected_pages)
        answer = _answer_from_evidence(
            payload.question, evidence, selected_pages, model, timeout=settings.llm_timeout_seconds
        )
        latency_ms = int((time.perf_counter() - started) * 1000)

        page_start = int(selected_pages.split("-")[0].split(",")[0])
        page_end = int(selected_pages.split("-")[-1].split(",")[-1])
        section = find_covering_section(structure, page_start, page_end)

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
        {"step": 1, "action": "load_structure", "detail": "读取 PageIndex 文档结构"},
        {"step": 2, "action": "select_pages", "detail": f"{selected_pages} | {select_reason}"},
        {"step": 3, "action": "fetch_evidence", "detail": f"读取证据页 {selected_pages}"},
        {"step": 4, "action": "generate_answer", "detail": "基于证据页内容生成答案"},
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
        model=model,
    )

    return AskResponse(
        session_id=payload.session_id,
        app_doc_id=payload.app_doc_id,
        answer=answer,
        selected_pages=selected_pages,
        citations=citations,
        retrieval_trace=retrieval_trace if payload.return_retrieval_trace else [],
        latency_ms=latency_ms,
        model=model,
    )
