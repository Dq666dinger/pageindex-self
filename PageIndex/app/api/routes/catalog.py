from fastapi import APIRouter, HTTPException, Query

from app.schemas import CatalogRecord, CategoryTreeNode
from services.catalog_service import get_document, list_categories_tree, list_documents


router = APIRouter(prefix="/catalog", tags=["catalog"])


# ---------------------------------------------------------------------------
# 分类树
# ---------------------------------------------------------------------------


@router.get("/categories/tree", response_model=list[CategoryTreeNode])
def catalog_categories_tree() -> list[CategoryTreeNode]:
    """动态分类树 — 从 documents.category_path 构建。"""
    return list_categories_tree()


# ---------------------------------------------------------------------------
# 文档目录
# ---------------------------------------------------------------------------


@router.get("/documents", response_model=list[CatalogRecord])
def catalog_list(
    category_path: str | None = Query(None, description="按分类路径过滤"),
    include_subcategories: bool = Query(False, description="是否包含子分类"),
) -> list[CatalogRecord]:
    return list_documents(category_path=category_path, include_subcategories=include_subcategories)


@router.get("/documents/{app_doc_id}", response_model=CatalogRecord)
def catalog_get(app_doc_id: str) -> CatalogRecord:
    record = get_document(app_doc_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return record
