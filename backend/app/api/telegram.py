"""Telegram webhook endpoint: POST /telegram/webhook/{agent_slug}."""
from __future__ import annotations

import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.core.logging import get_logger
from app.telegram.gateway import SECRET_HEADER
from app.telegram.models import TgUpdate

router = APIRouter(tags=["telegram"])
log = get_logger("telegram_webhook")

_NOT_FOUND = JSONResponse({"detail": "Not Found"}, status_code=404)


@router.post("/telegram/webhook/{slug}", include_in_schema=False)
async def webhook(slug: str, request: Request) -> JSONResponse:
    gw = getattr(request.app.state, "telegram", None)
    # Unknown and unconfigured bots look identical to any other missing route.
    if gw is None or slug not in gw.bots:
        return _NOT_FOUND
    if not gw.verify_secret(slug, request.headers.get(SECRET_HEADER)):
        log.warning("telegram_bad_secret", agent=slug, client=request.client.host if request.client else None)
        return JSONResponse({"detail": "Unauthorized"}, status_code=401)

    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > gw.max_body_bytes):
        return JSONResponse({"detail": "Payload Too Large"}, status_code=413)
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > gw.max_body_bytes:
            return JSONResponse({"detail": "Payload Too Large"}, status_code=413)

    try:
        update = TgUpdate.model_validate_json(bytes(body))
        raw = json.loads(bytes(body))
    except (ValidationError, ValueError) as exc:
        # Authenticated as Telegram, so answer 200: a non-2xx makes Telegram redeliver the same bad update.
        log.warning("telegram_bad_update", agent=slug, error=type(exc).__name__)
        return JSONResponse({"ok": True, "ignored": "invalid update"})

    if not await gw.accept(slug, update):
        return JSONResponse({"ok": True, "duplicate": True})
    await gw.dispatch(slug, update, raw)
    return JSONResponse({"ok": True})
