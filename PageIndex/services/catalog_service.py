from __future__ import annotations

import json
from typing import Any

from sqlalchemy import or_

from app.db import session_scope
from app.models import DocumentRecord
from app.schemas import CatalogRecord, CategoryTreeNode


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


# ---------------------------------------------------------------------------
# 分类树 — 从 documents.category_path 动态构建
# ---------------------------------------------------------------------------


def list_categories_tree() -> list[CategoryTreeNode]:
    """动态分类树。数据来源：documents.category_path。

    document_count 规则：
    - direct_document_count 仅在该 category_path 的终点节点 +1
    - 最终递归汇总：document_count = direct + sum(children.document_count)
    """
    with session_scope() as session:
        rows = (
            session.query(DocumentRecord.category_path)
            .filter(DocumentRecord.category_path != "")
            .order_by(DocumentRecord.category_path.asc())
            .all()
        )

    paths = [r[0] for r in rows if r[0]]

    # 构建临时树：{name: {"_children": {}, "_direct": 0}}
    root: dict[str, dict[str, Any]] = {}
    for p in paths:
        parts = p.split("/")
        node = root
        for i, part in enumerate(parts):
            if part not in node:
                node[part] = {"_children": {}, "_direct": 0}
            if i == len(parts) - 1:
                node[part]["_direct"] += 1
            node = node[part]["_children"]

    nodes = [_serialize_node(name, data) for name, data in root.items()]
    return [_build_path_name(n) for n in nodes]


def _serialize_node(name: str, data: dict[str, Any]) -> CategoryTreeNode:
    """递归序列化，汇总 document_count。"""
    children = [
        _serialize_node(child_name, child_data)
        for child_name, child_data in sorted(data["_children"].items())
    ]
    document_count = data["_direct"] + sum(c.document_count for c in children)
    # path_name: 从根到此节点的完整路径
    # 这里只存 name，上游调用方可自行拼接
    return CategoryTreeNode(
        name=name,
        path_name=name,  # 路由层调用后会在响应中体现层级
        document_count=document_count,
        children=children,
    )


def _build_path_name(tree_node: CategoryTreeNode, parent_path: str = "") -> CategoryTreeNode:
    """递归补全 path_name。"""
    path = f"{parent_path}/{tree_node.name}" if parent_path else tree_node.name
    tree_node.path_name = path
    tree_node.children = [_build_path_name(c, path) for c in tree_node.children]
    return tree_node


# ---------------------------------------------------------------------------
# 文档列表（带分类过滤）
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


def list_documents(
    category_path: str | None = None,
    include_subcategories: bool = False,
) -> list[CatalogRecord]:
    with session_scope() as session:
        query = session.query(DocumentRecord)
        if category_path:
            query = _apply_category_filter(query, category_path, include_subcategories)
        rows = query.order_by(DocumentRecord.id.desc()).all()
        return [_to_schema(row) for row in rows]


def get_document(app_doc_id: str) -> CatalogRecord | None:
    with session_scope() as session:
        row = session.query(DocumentRecord).filter(DocumentRecord.app_doc_id == app_doc_id).one_or_none()
        return _to_schema(row) if row else None
