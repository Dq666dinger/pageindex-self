from __future__ import annotations

import json

from app.db import session_scope
from app.models import AuditRecord
from app.schemas import AuditResponse


def write_audit(
    *,
    session_id: str,
    app_doc_id: str,
    question: str,
    selected_pages: str,
    citations: list[dict],
    retrieval_trace: list[dict],
    answer: str,
    latency_ms: int,
    model: str,
) -> None:
    with session_scope() as session:
        row = AuditRecord(
            session_id=session_id,
            app_doc_id=app_doc_id,
            question=question,
            selected_pages=selected_pages,
            citations_json=json.dumps(citations, ensure_ascii=False),
            retrieval_trace_json=json.dumps(retrieval_trace, ensure_ascii=False),
            answer_excerpt=answer[:500],
            latency_ms=latency_ms,
            model=model,
        )
        session.add(row)


def list_recent_audits(limit: int = 50) -> list[AuditResponse]:
    with session_scope() as session:
        rows = session.query(AuditRecord).order_by(AuditRecord.id.desc()).limit(limit).all()
        return [
            AuditResponse(
                id=row.id,
                session_id=row.session_id,
                app_doc_id=row.app_doc_id,
                question=row.question,
                selected_pages=row.selected_pages,
                latency_ms=row.latency_ms,
                model=row.model,
            )
            for row in rows
        ]
