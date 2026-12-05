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


@router.get("/health/summary")
async def summary(request: Request, settings: Settings = Depends(get_settings)) -> JSONResponse:
    """Public status (status page, uptime monitors): component states only, no details, counts or errors.
    The full report (/health) is for the internal network; nginx does not expose it."""
    st = request.app.state
    report = await full_report(settings, getattr(st, "services", None), getattr(st, "telegram", None),
                               getattr(st, "telegram_bots", None))
    body = {"status": report["status"], "components": {c["name"]: c["status"] for c in report["components"]}}
    return JSONResponse(body, status_code=503 if report["status"] == "down" else 200,
                        headers={"Cache-Control": "no-store"})
