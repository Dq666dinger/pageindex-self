import logging
import traceback

from fastapi import APIRouter, HTTPException

from app.schemas import AskRequest, AskResponse
from services.ask_service import ask_document

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ask", tags=["ask"])


@router.post("", response_model=AskResponse)
def ask(payload: AskRequest) -> AskResponse:
    try:
        return ask_document(payload)
    except Exception as e:
        logger.error(f"Ask failed: {type(e).__name__}: {e}")
        logger.error(traceback.format_exc())
        raise HTTPException(status_code=500, detail=f"{type(e).__name__}: {str(e)}")
