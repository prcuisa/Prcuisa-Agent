"""Dashboard API authentication (ADR-009).

The dashboard forwards the user's Supabase access token. We verify it ourselves (HS256 with the project's JWT
secret, or ES256/RS256 against the project's JWKS), require audience ``authenticated`` and an expiry, then look
the user up in organization_members: no membership, no access. Roles: viewer reads; admin/owner may change
things, and only from an MFA-verified session (``aal2``) unless REQUIRE_MFA_FOR_WRITES=false.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from functools import lru_cache
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, Request

from app.config import Settings, get_settings
from app.core.logging import get_logger

log = get_logger("auth")

WRITE_ROLES = frozenset({"owner", "admin"})


@dataclass(frozen=True)
class Principal:
    user_id: UUID
    email: str | None
    organization_id: UUID
    role: str
    aal: str
    expires_at: int

    @property
    def mfa(self) -> bool:
        return self.aal == "aal2"


@lru_cache(maxsize=4)
def _jwks_client(url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(url, cache_keys=True, lifespan=600, timeout=5)


async def verify_token(token: str, settings: Settings) -> dict:
    opts = {"require": ["exp", "sub", "aud"]}
    try:
        if settings.supabase_jwks_url:
            key = await asyncio.to_thread(lambda: _jwks_client(settings.supabase_jwks_url).get_signing_key_from_jwt(token).key)
            return jwt.decode(token, key, algorithms=["ES256", "RS256"], audience=settings.supabase_jwt_audience,
                              options=opts, leeway=30)
        if settings.supabase_jwt_secret is not None:
            return jwt.decode(token, settings.supabase_jwt_secret.get_secret_value(), algorithms=["HS256"],
                              audience=settings.supabase_jwt_audience, options=opts, leeway=30)
    except jwt.PyJWTError as exc:
        raise HTTPException(401, "invalid token") from exc
    raise HTTPException(503, "dashboard authentication is not configured (SUPABASE_JWT_SECRET or SUPABASE_JWKS_URL)")


async def get_principal(request: Request, settings: Settings = Depends(get_settings)) -> Principal:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer ") or len(header) > 8192:
        raise HTTPException(401, "missing bearer token")
    claims = await verify_token(header[7:].strip(), settings)
    try:
        user_id = UUID(claims["sub"])
    except (ValueError, KeyError) as exc:
        raise HTTPException(401, "invalid subject") from exc
    pool = request.app.state.pool
    if pool is None:
        raise HTTPException(503, "database not configured")
    row = await pool.fetchrow(
        """SELECT m.role::text AS role, o.id AS org FROM public.organization_members m
           JOIN public.organizations o ON o.id = m.organization_id
           WHERE m.user_id = $1 AND o.slug = $2""", user_id, settings.organization_slug)
    if row is None:
        log.warning("dashboard_access_denied", reason="not a member")
        raise HTTPException(403, "not a member of this organization")
    return Principal(user_id=user_id, email=claims.get("email"), organization_id=row["org"], role=row["role"],
                     aal=str(claims.get("aal", "aal1")), expires_at=int(claims["exp"]))


async def require_writer(p: Principal = Depends(get_principal), settings: Settings = Depends(get_settings)) -> Principal:
    if p.role not in WRITE_ROLES:
        raise HTTPException(403, "your role cannot make changes")
    if settings.require_mfa_for_writes and not p.mfa:
        raise HTTPException(403, "multi-factor authentication required for this action")
    return p


async def require_admin_read(p: Principal = Depends(get_principal)) -> Principal:
    if p.role not in WRITE_ROLES:
        raise HTTPException(403, "admins only")
    return p
