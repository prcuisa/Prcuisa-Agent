"""n8n integration (brief section 2/12): outbound, signed webhook calls and a health check.

* ``health()`` calls n8n's ``GET /healthz`` (``{"status": "ok"}`` when the instance is up).
* ``trigger(path, payload)`` POSTs JSON to ``{base}/webhook/{path}`` with
  ``X-PRCUISA-Timestamp`` and ``X-PRCUISA-Signature: sha256=<hex HMAC-SHA256(secret, "<timestamp>.<body>")>``.
  The receiving workflow must verify the signature and reject timestamps older than 5 minutes; a verification
  snippet for an n8n Code node is in docs/07-operations-runbook.md.

Nothing in the agents calls ``trigger`` yet: no n8n workflows exist. When one is added, the calling tool must be
granted in the agent's YAML (and approval-gated if it acts outside the system).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from typing import Any

import httpx

_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_/-]{0,199}$")


class N8nError(Exception):
    pass


def sign(secret: str, timestamp: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def verify(secret: str, timestamp: str, body: bytes, signature: str, *, max_age_s: int = 300, now: float | None = None) -> bool:
    """Reference verifier (the same check the n8n workflow performs)."""
    try:
        if abs((now or time.time()) - int(timestamp)) > max_age_s:
            return False
    except ValueError:
        return False
    return hmac.compare_digest(sign(secret, timestamp, body), signature)


class N8nClient:
    def __init__(self, base_url: str, secret: str, *, timeout_s: float = 10.0, transport: httpx.AsyncBaseTransport | None = None,
                 allow_http: bool = False):
        if not (base_url.startswith("https://") or (allow_http and base_url.startswith("http://"))):
            raise N8nError("N8N_BASE_URL must use https://")
        if len(secret) < 32:
            raise N8nError("N8N_WEBHOOK_SECRET must be at least 32 characters")
        self._base, self._secret = base_url.rstrip("/"), secret
        self._http = httpx.AsyncClient(timeout=timeout_s, transport=transport, follow_redirects=False)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def health(self) -> str:
        r = await self._http.get(f"{self._base}/healthz")
        if r.status_code != 200:
            raise N8nError(f"n8n /healthz answered {r.status_code}")
        try:
            status = r.json().get("status")
        except ValueError as exc:
            raise N8nError("n8n /healthz did not return JSON") from exc
        if status != "ok":
            raise N8nError(f"n8n reports status {status!r}")
        return "healthz ok"

    async def trigger(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not _PATH.match(path) or ".." in path:
            raise N8nError("invalid webhook path")
        body = json.dumps(payload, separators=(",", ":"), default=str).encode()
        ts = str(int(time.time()))
        r = await self._http.post(f"{self._base}/webhook/{path}", content=body, headers={
            "Content-Type": "application/json", "X-PRCUISA-Timestamp": ts, "X-PRCUISA-Signature": sign(self._secret, ts, body)})
        if r.status_code >= 400:
            raise N8nError(f"n8n webhook answered {r.status_code}")
        try:
            return r.json() if r.content else {}
        except ValueError:
            return {"text": r.text[:2000]}


def client_from_settings(settings, **kw) -> N8nClient | None:
    if not settings.n8n_base_url or settings.n8n_webhook_secret is None:
        return None
    from urllib.parse import urlparse
    host = urlparse(settings.n8n_base_url).hostname or ""
    # Plain HTTP only off production, or to a Docker service name on the private network (e.g. http://n8n:5678).
    internal = bool(host) and "." not in host and host != "localhost"
    return N8nClient(settings.n8n_base_url, settings.n8n_webhook_secret.get_secret_value(),
                     allow_http=settings.environment != "production" or internal, **kw)
