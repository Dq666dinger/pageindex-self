from fastapi import APIRouter

from app.core.settings import get_settings
from app.schemas import HealthResponse


router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    settings = get_settings()
    return HealthResponse(
        status="ok",
        app_name=settings.app_name,
        environment=settings.environment,
        sqlite_path=str(settings.sqlite_path),
        pageindex_upstream_path=str(settings.pageindex_upstream_path),
        pageindex_workspace_path=str(settings.pageindex_workspace_path),
    )
