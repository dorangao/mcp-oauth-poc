from __future__ import annotations

import json
from dataclasses import dataclass

import jwt
from jwt import PyJWTError
from starlette.datastructures import Headers
from starlette.responses import Response

from app.auth_context import Principal, current_principal


@dataclass(frozen=True)
class AuthConfig:
    issuer: str
    audience: str
    required_scopes: list[str]
    resource_metadata_url: str
    public_key_pem: bytes


def _unauthorized(cfg: AuthConfig, detail: str = "invalid_token") -> Response:
    # For many MCP clients, WWW-Authenticate with resource_metadata is the trigger
    # to fetch PRM and begin OAuth. See MCP auth guidance and PRM usage.
    www_auth = (
        f'Bearer error="{detail}", '
        f'resource_metadata="{cfg.resource_metadata_url}", '
        f'scope="{" ".join(cfg.required_scopes)}"'
    )
    return Response(
        content=json.dumps({"error": detail}),
        status_code=401,
        media_type="application/json",
        headers={"WWW-Authenticate": www_auth},
    )


class BearerAuthASGIMiddleware:
    """
    ASGI middleware that protects an entire mounted app (e.g. /mcp).
    Validates JWT (RS256), issuer, audience, scopes.
    Stores principal in a contextvar for tools to access.
    """

    def __init__(self, app, cfg: AuthConfig):
        self.app = app
        self.cfg = cfg

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        authz = headers.get("authorization")
        if not authz or not authz.lower().startswith("bearer "):
            resp = _unauthorized(self.cfg, "missing_token")
            await resp(scope, receive, send)
            return

        token = authz.split(" ", 1)[1].strip()
        try:
            payload = jwt.decode(
                token,
                self.cfg.public_key_pem,
                algorithms=["RS256"],
                issuer=self.cfg.issuer,
                audience=self.cfg.audience,
                options={"require": ["exp", "iss", "aud"]},
            )
            scope_str = payload.get("scope", "")
            scopes = [s for s in scope_str.split() if s]
            for req in self.cfg.required_scopes:
                if req not in scopes:
                    resp = _unauthorized(self.cfg, "insufficient_scope")
                    await resp(scope, receive, send)
                    return

            principal = Principal(
                sub=str(payload.get("sub", "unknown")),
                client_id=str(payload.get("client_id", "unknown")),
                scopes=scopes,
            )
            token_ctx = current_principal.set(principal)
            try:
                await self.app(scope, receive, send)
            finally:
                current_principal.reset(token_ctx)

        except PyJWTError:
            resp = _unauthorized(self.cfg, "invalid_token")
            await resp(scope, receive, send)
            return
