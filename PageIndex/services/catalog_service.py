from __future__ import annotations

import json
from typing import Any

from app.db import session_scope
from app.models import DocumentRecord
from app.schemas import (
    CatalogRecord,
    CategoryTreeNode,
    DocumentStructureResponse,
    DocumentStructureSummary,
)
from services import retrieval_core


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


def list_categories_tree() -> list[CategoryTreeNode]:
    with session_scope() as session:
        rows = (
            retrieval_core.apply_searchable_filter(session.query(DocumentRecord.category_path))
            .filter(DocumentRecord.category_path != "")
            .all()
        )

    paths = [row[0] for row in rows if row[0]]
    root: dict[str, dict[str, Any]] = {}
    for path in paths:
        parts = path.split("/")
        node = root
        for index, part in enumerate(parts):
            if part not in node:
                node[part] = {"_children": {}, "_direct": 0}
            if index == len(parts) - 1:
                node[part]["_direct"] += 1
            node = node[part]["_children"]

    nodes = [_serialize_node(name, data) for name, data in sorted(root.items())]
    return [_build_path_name(node) for node in nodes]


def _serialize_node(name: str, data: dict[str, Any]) -> CategoryTreeNode:
    children = [
        _serialize_node(child_name, child_data)
        for child_name, child_data in sorted(data["_children"].items())
    ]
    document_count = data["_direct"] + sum(child.document_count for child in children)
    return CategoryTreeNode(
        name=name,
        path_name=name,
        document_count=document_count,
        children=children,
    )


def _build_path_name(tree_node: CategoryTreeNode, parent_path: str = "") -> CategoryTreeNode:
    path = f"{parent_path}/{tree_node.name}" if parent_path else tree_node.name
    tree_node.path_name = path
    tree_node.children = [_build_path_name(child, path) for child in tree_node.children]
    return tree_node


def list_documents(
    category_path: str | None = None,
    include_subcategories: bool = False,
    status: str = "completed",
) -> list[CatalogRecord]:
    with session_scope() as session:
        query = session.query(DocumentRecord)
        if category_path:
            query = retrieval_core.apply_category_filter(query, category_path, include_subcategories)
        if status == "completed":
            query = retrieval_core.apply_searchable_filter(query)
        elif status == "disabled":
            query = query.filter(DocumentRecord.status == "disabled")
        rows = query.order_by(DocumentRecord.id.desc()).all()
        return [_to_schema(row) for row in rows]


def get_document(app_doc_id: str) -> CatalogRecord | None:
    with session_scope() as session:
        row = session.query(DocumentRecord).filter(DocumentRecord.app_doc_id == app_doc_id).one_or_none()
        return _to_schema(row) if row else None


_ALLOWED_PATCH_FIELDS = {
    "doc_name",
    "category_path",
    "tags",
    "source_department",
    "security_level",
    "owner",
    "status",
}


def update_document(app_doc_id: str, patch: dict[str, Any]) -> CatalogRecord:
    forbidden = set(patch.keys()) - _ALLOWED_PATCH_FIELDS
    if forbidden:
        raise ValueError(f"Cannot modify fields: {', '.join(sorted(forbidden))}")

    if "status" in patch and patch["status"] not in ("completed", "disabled"):
        raise ValueError(f"Invalid status: {patch['status']} (allowed: completed, disabled)")

    with session_scope() as session:
        row = session.query(DocumentRecord).filter(DocumentRecord.app_doc_id == app_doc_id).one_or_none()
        if row is None:
            raise ValueError(f"Document not found: {app_doc_id}")

        if "doc_name" in patch:
            row.doc_name = patch["doc_name"]
        if "category_path" in patch:
            row.category_path = patch["category_path"]
        if "tags" in patch:
            row.tags_json = json.dumps(patch["tags"], ensure_ascii=False)
        if "source_department" in patch:
            row.source_department = patch["source_department"]
        if "security_level" in patch:
            row.security_level = patch["security_level"]
        if "owner" in patch:
            row.owner = patch["owner"]
        if "status" in patch:
            row.status = patch["status"]

        session.flush()
        result = _to_schema(row)
        session.expunge(row)
        return result


def get_document_structure_info(app_doc_id: str) -> DocumentStructureResponse:
    from services.pageindex_service import get_document_structure

    with session_scope() as session:
        row = session.query(DocumentRecord).filter(DocumentRecord.app_doc_id == app_doc_id).one_or_none()
        if row is None:
            raise ValueError(f"Document not found: {app_doc_id}")

        doc_name = row.doc_name or ""
        doc_type = row.doc_type or ""
        status = row.status or ""
        category_path = row.category_path or ""
        pageindex_doc_id = row.pageindex_doc_id

    try:
        structure = json.loads(get_document_structure(pageindex_doc_id))
    except Exception:
        structure = []

    if isinstance(structure, dict) and structure.get("error"):
        structure = []

    summary = _compute_structure_summary(structure if isinstance(structure, list) else [])

    return DocumentStructureResponse(
        app_doc_id=app_doc_id,
        pageindex_doc_id=pageindex_doc_id,
        doc_name=doc_name,
        doc_type=doc_type,
        status=status,
        category_path=category_path,
        summary=summary,
        structure_tree=structure if isinstance(structure, list) else [],
    )


def _compute_structure_summary(structure: list[dict[str, Any]]) -> DocumentStructureSummary:
    root_node_count = len(structure)
    total_node_count = 0
    max_depth = 0
    has_page = False
    has_line = False

    def visit(nodes: list[dict[str, Any]], depth: int) -> None:
        nonlocal total_node_count, max_depth, has_page, has_line
        for node in nodes:
            total_node_count += 1
            max_depth = max(max_depth, depth)
            if isinstance(node.get("start_index"), int) or isinstance(node.get("end_index"), int):
                has_page = True
            if isinstance(node.get("line_num"), int):
                has_line = True
            children = node.get("nodes") or node.get("children") or []
            if children:
                visit(children, depth + 1)

    visit(structure, 1)

    if has_page and has_line:
        index_mode = "mixed"
    elif has_page:
        index_mode = "page"
    elif has_line:
        index_mode = "line"
    else:
        index_mode = "unknown"

    return DocumentStructureSummary(
        root_node_count=root_node_count,
        total_node_count=total_node_count,
        max_depth=max_depth,
        index_mode=index_mode,
    )
