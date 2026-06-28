from fastapi import APIRouter, Body, HTTPException, Query

from app.schemas import (
    CatalogRecord,
    CategoryTreeNode,
    DocumentPatchRequest,
    DocumentStructureResponse,
)
from services.catalog_service import (
    get_document,
    get_document_structure_info,
    list_categories_tree,
    list_documents,
    update_document,
)


router = APIRouter(prefix="/catalog", tags=["catalog"])


# ---------------------------------------------------------------------------
# 分类树
# ---------------------------------------------------------------------------


@router.get("/categories/tree", response_model=list[CategoryTreeNode])
def catalog_categories_tree() -> list[CategoryTreeNode]:
    """动态分类树 — 仅从 completed 文档的 category_path 构建。"""
    return list_categories_tree()


# ---------------------------------------------------------------------------
# 文档目录
# ---------------------------------------------------------------------------


@router.get("/documents", response_model=list[CatalogRecord])
def catalog_list(
    category_path: str | None = Query(None, description="按分类路径过滤"),
    include_subcategories: bool = Query(False, description="是否包含子分类"),
    status: str = Query("completed", description="completed | disabled | all"),
) -> list[CatalogRecord]:
    """文档列表。默认只返回 completed（白名单）。"""
    return list_documents(
        category_path=category_path,
        include_subcategories=include_subcategories,
        status=status,
    )


@router.get("/documents/{app_doc_id}", response_model=CatalogRecord)
def catalog_get(app_doc_id: str) -> CatalogRecord:
    record = get_document(app_doc_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return record


# ---------------------------------------------------------------------------
# P3 文档治理
# ---------------------------------------------------------------------------


@router.patch("/documents/{app_doc_id}", response_model=CatalogRecord)
def catalog_patch(app_doc_id: str, patch: DocumentPatchRequest) -> CatalogRecord:
    """修正文档元数据。仅允许修改开放字段，禁止修改 version/路径字段。"""
    # 只传非 None 字段
    patch_dict = {k: v for k, v in patch.model_dump().items() if v is not None}
    if not patch_dict:
        raise HTTPException(status_code=400, detail="No fields to update")
    try:
        return update_document(app_doc_id, patch_dict)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ---------------------------------------------------------------------------
# P3 结构诊断
# ---------------------------------------------------------------------------


@router.get("/documents/{app_doc_id}/structure", response_model=DocumentStructureResponse)
def catalog_structure(app_doc_id: str) -> DocumentStructureResponse:
    """文档结构树诊断 — disabled 文档也可查看。"""
    try:
        return get_document_structure_info(app_doc_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
