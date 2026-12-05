from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.config import Settings, get_settings
from app.core.health import full_report

router = APIRouter(tags=["health"])


@router.get("/health/live")
async def live() -> dict:
    """Liveness: the process is up. Used by Docker HEALTHCHECK."""
    return {"status": "ok"}


@router.get("/health")
async def health(request: Request, settings: Settings = Depends(get_settings)) -> JSONResponse:
    """Readiness: real status of each dependency. 503 when a critical dependency is down."""
    st = request.app.state
    report = await full_report(settings, getattr(st, "services", None), getattr(st, "telegram", None),
                               getattr(st, "telegram_bots", None))
    return JSONResponse(report, status_code=503 if report["status"] == "down" else 200)
