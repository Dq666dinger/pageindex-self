from fastapi import APIRouter

from app.schemas import AuditResponse
from services.audit_service import list_recent_audits


router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("/records", response_model=list[AuditResponse])
def audit_records(limit: int = 50) -> list[AuditResponse]:
    return list_recent_audits(limit=limit)
