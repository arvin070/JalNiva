from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.config import Settings, get_settings

router = APIRouter(tags=["meta"])


@router.get("/version")
def version(settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, str]:
    return {
        "service": settings.app_name,
        "version": settings.app_version,
        "api_version": "v1",
        "environment": settings.environment,
    }
