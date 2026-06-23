from __future__ import annotations

import json

from app.db import session_scope
from app.models import DocumentRecord
from app.schemas import CatalogRecord


def _to_schema(row: DocumentRecord) -> CatalogRecord:
    return CatalogRecord(
        app_doc_id=row.app_doc_id,
        pageindex_doc_id=row.pageindex_doc_id,
        doc_name=row.doc_name,
        doc_type=row.doc_type,
        source_path=row.source_path,
        source_department=row.source_department,
        security_level=row.security_level,
        tags=json.loads(row.tags_json or "[]"),
        version=row.version,
        owner=row.owner,
        status=row.status,
        batch_id=row.batch_id or "",
        source_root=row.source_root or "",
        relative_path=row.relative_path or "",
        category_path=row.category_path or "",
    )


def list_documents() -> list[CatalogRecord]:
    with session_scope() as session:
        rows = session.query(DocumentRecord).order_by(DocumentRecord.id.desc()).all()
        return [_to_schema(row) for row in rows]


def get_document(app_doc_id: str) -> CatalogRecord | None:
    with session_scope() as session:
        row = session.query(DocumentRecord).filter(DocumentRecord.app_doc_id == app_doc_id).one_or_none()
        return _to_schema(row) if row else None
