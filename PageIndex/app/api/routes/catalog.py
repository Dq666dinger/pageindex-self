from fastapi import APIRouter, HTTPException

from app.schemas import CatalogRecord
from services.catalog_service import get_document, list_documents


router = APIRouter(prefix="/catalog", tags=["catalog"])


@router.get("/documents", response_model=list[CatalogRecord])
def catalog_list() -> list[CatalogRecord]:
    return list_documents()


@router.get("/documents/{app_doc_id}", response_model=CatalogRecord)
def catalog_get(app_doc_id: str) -> CatalogRecord:
    record = get_document(app_doc_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Document not found")
    return record
