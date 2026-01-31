from __future__ import annotations

import base64
import hashlib
import os
import time
from contextlib import asynccontextmanager
from urllib.parse import urlencode

import jwt
from jwt import PyJWTError
from fastapi import Depends, FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import RedirectResponse, JSONResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from starlette.routing import Mount

from mcp.server.fastmcp import FastMCP

from app.auth_context import Principal, current_principal
from app.jwk import load_or_create_rsa_keypair
from app.notes_store import init_db as notes_init, seed_user
from app.oauth_store import (
    create_auth_code,
    create_refresh_token,
    get_client,
    init_db as oauth_init,
    pop_auth_code,
    pop_refresh_token,
    register_client,
)
from app.tools import add_note, list_notes, nemotron_answer, whoami


templates = Jinja2Templates(directory="app/templates")

PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "http://localhost:8080").rstrip("/")
MCP_MOUNT_PATH = "/mcp"
RESOURCE_AUDIENCE = f"{PUBLIC_BASE_URL}{MCP_MOUNT_PATH}"
REQUIRED_SCOPES = ["mcp:tools"]


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("utf-8")).digest()
    return _b64url(digest)


# ---------- OAuth models ----------
class RegisterRequest(BaseModel):
    client_name: str = "Example MCP Client"
    redirect_uris: list[str]
    scope: str = "mcp:tools"


# ---------- App init ----------
oauth_init()
notes_init()

keys = load_or_create_rsa_keypair()


def mint_access_token(*, sub: str, client_id: str, scope: str, ttl_seconds: int = 3600) -> str:
    now = int(time.time())
    payload = {
        "iss": PUBLIC_BASE_URL,
        "aud": RESOURCE_AUDIENCE,
        "iat": now,
        "exp": now + ttl_seconds,
        "sub": sub,
        "client_id": client_id,
        "scope": scope,
    }
    return jwt.encode(
        payload,
        keys.private_pem,
        algorithm="RS256",
        headers={"kid": keys.kid},
    )


# ---------- Auth dependency ----------
security = HTTPBearer(auto_error=False)


def _make_401_response(detail: str = "invalid_token") -> Response:
    """Create a 401 response with proper WWW-Authenticate header for MCP OAuth discovery."""
    www_auth = (
        f'Bearer error="{detail}", '
        f'resource_metadata="{PUBLIC_BASE_URL}/.well-known/oauth-protected-resource", '
        f'scope="{" ".join(REQUIRED_SCOPES)}"'
    )
    return JSONResponse(
        content={"error": detail},
        status_code=401,
        headers={"WWW-Authenticate": www_auth},
    )


async def verify_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
) -> Principal:
    """Verify JWT token and return Principal. Raises HTTP 401 if invalid."""
    if not credentials:
        raise HTTPException(status_code=401, detail="missing_token")
    
    token = credentials.credentials
    try:
        payload = jwt.decode(
            token,
            keys.public_pem,
            algorithms=["RS256"],
            issuer=PUBLIC_BASE_URL,
            audience=RESOURCE_AUDIENCE,
            options={"require": ["exp", "iss", "aud"]},
        )
        scope_str = payload.get("scope", "")
        scopes = [s for s in scope_str.split() if s]
        
        for req in REQUIRED_SCOPES:
            if req not in scopes:
                raise HTTPException(status_code=401, detail="insufficient_scope")
        
        return Principal(
            sub=str(payload.get("sub", "unknown")),
            client_id=str(payload.get("client_id", "unknown")),
            scopes=scopes,
        )
    except PyJWTError:
        raise HTTPException(status_code=401, detail="invalid_token")


# ---------- MCP server ----------
mcp = FastMCP(
    name="Ollama Nemotron MCP (OAuth Hosted)",
    instructions="Tools: whoami, list_notes, add_note, nemotron_answer",
)


@mcp.tool()
def whoami_tool() -> dict:
    """Get information about the currently authenticated user."""
    return whoami()


@mcp.tool()
def list_notes_tool() -> dict:
    """List all notes for the authenticated user."""
    return list_notes()


@mcp.tool()
def add_note_tool(text: str) -> dict:
    """Add a new note for the authenticated user."""
    return add_note(text)


@mcp.tool()
async def nemotron_answer_tool(prompt: str) -> dict:
    """Ask Nemotron (via Ollama) a question and get an answer."""
    return await nemotron_answer(prompt)


# Create MCP ASGI app (this initializes the session manager)
mcp_asgi_app = mcp.streamable_http_app()


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with mcp.session_manager.run():
        yield


app = FastAPI(lifespan=lifespan)


# ---------- Discovery endpoints ----------
@app.get("/.well-known/jwks.json")
def jwks():
    return keys.jwks


@app.get("/.well-known/oauth-authorization-server")
def as_metadata():
    return {
        "issuer": PUBLIC_BASE_URL,
        "authorization_endpoint": f"{PUBLIC_BASE_URL}/authorize",
        "token_endpoint": f"{PUBLIC_BASE_URL}/token",
        "registration_endpoint": f"{PUBLIC_BASE_URL}/register",
        "jwks_uri": f"{PUBLIC_BASE_URL}/.well-known/jwks.json",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_methods_supported": ["none"],
        "code_challenge_methods_supported": ["S256"],
        "scopes_supported": ["mcp:tools"],
    }


@app.get("/.well-known/oauth-protected-resource")
def protected_resource_metadata():
    return {
        "resource": RESOURCE_AUDIENCE,
        "authorization_servers": [PUBLIC_BASE_URL],
        "bearer_methods_supported": ["header"],
        "jwks_uri": f"{PUBLIC_BASE_URL}/.well-known/jwks.json",
        "scopes_supported": ["mcp:tools"],
    }


# ---------- OAuth endpoints ----------
@app.post("/register")
def register(req: RegisterRequest):
    if not req.redirect_uris:
        raise HTTPException(400, "redirect_uris_required")
    for u in req.redirect_uris:
        if not (u.startswith("http://") or u.startswith("https://")):
            raise HTTPException(400, f"invalid_redirect_uri: {u}")
    out = register_client(req.client_name, req.redirect_uris, req.scope)
    return out


@app.get("/authorize")
def authorize_form(
    request: Request,
    client_id: str,
    redirect_uri: str,
    response_type: str = "code",
    scope: str = "mcp:tools",
    state: str | None = None,
    code_challenge: str | None = None,
    code_challenge_method: str = "S256",
):
    client = get_client(client_id)
    if not client:
        raise HTTPException(400, "invalid_client")
    if redirect_uri not in client["redirect_uris"]:
        raise HTTPException(400, "invalid_redirect_uri")
    if response_type != "code":
        raise HTTPException(400, "unsupported_response_type")
    if code_challenge_method != "S256" or not code_challenge:
        raise HTTPException(400, "pkce_required")

    return templates.TemplateResponse(
        "consent.html",
        {
            "request": request,
            "client_id": client_id,
            "client_name": client.get("client_name", client_id),
            "redirect_uri": redirect_uri,
            "scope": scope,
            "state": state or "",
            "code_challenge": code_challenge,
        },
    )


@app.post("/authorize")
def authorize_submit(
    client_id: str = Form(...),
    redirect_uri: str = Form(...),
    scope: str = Form("mcp:tools"),
    state: str = Form(""),
    code_challenge: str = Form(...),
    username: str = Form(...),
    password: str = Form(...),
    approve: str = Form(...),
):
    client = get_client(client_id)
    if not client or redirect_uri not in client["redirect_uris"]:
        raise HTTPException(400, "invalid_client_or_redirect")

    if approve != "yes":
        qs = urlencode({"error": "access_denied", "state": state})
        return RedirectResponse(f"{redirect_uri}?{qs}", status_code=302)

    if not username or not password:
        qs = urlencode({"error": "invalid_request", "state": state})
        return RedirectResponse(f"{redirect_uri}?{qs}", status_code=302)

    sub = username
    seed_user(sub)

    code = create_auth_code(
        client_id=client_id,
        redirect_uri=redirect_uri,
        code_challenge=code_challenge,
        scope=scope,
        sub=sub,
    )
    qs = urlencode({"code": code, "state": state})
    return RedirectResponse(f"{redirect_uri}?{qs}", status_code=302)


@app.post("/token")
def token(
    grant_type: str = Form(...),
    client_id: str = Form(...),
    code: str | None = Form(None),
    redirect_uri: str | None = Form(None),
    code_verifier: str | None = Form(None),
    refresh_token: str | None = Form(None),
):
    if grant_type == "authorization_code":
        if not (code and redirect_uri and code_verifier):
            raise HTTPException(400, "invalid_request")

        data = pop_auth_code(code)
        if not data:
            raise HTTPException(400, "invalid_grant")
        if data["client_id"] != client_id or data["redirect_uri"] != redirect_uri:
            raise HTTPException(400, "invalid_grant")

        expected = data["code_challenge"]
        actual = _pkce_s256(code_verifier)
        if actual != expected:
            raise HTTPException(400, "invalid_grant")

        scope = data["scope"] or "mcp:tools"
        sub = data["sub"]

        access_token = mint_access_token(sub=sub, client_id=client_id, scope=scope)
        rt = create_refresh_token(client_id=client_id, scope=scope, sub=sub)

        return {
            "access_token": access_token,
            "token_type": "bearer",
            "expires_in": 3600,
            "scope": scope,
            "refresh_token": rt,
        }

    if grant_type == "refresh_token":
        if not refresh_token:
            raise HTTPException(400, "invalid_request")
        data = pop_refresh_token(refresh_token)
        if not data:
            raise HTTPException(400, "invalid_grant")
        if data["client_id"] != client_id:
            raise HTTPException(400, "invalid_grant")

        scope = data["scope"]
        sub = data["sub"]
        access_token = mint_access_token(sub=sub, client_id=client_id, scope=scope)
        rt = create_refresh_token(client_id=client_id, scope=scope, sub=sub)
        return {
            "access_token": access_token,
            "token_type": "bearer",
            "expires_in": 3600,
            "scope": scope,
            "refresh_token": rt,
        }

    raise HTTPException(400, "unsupported_grant_type")


@app.get("/healthz")
def healthz():
    return {"ok": True, "issuer": PUBLIC_BASE_URL, "audience": RESOURCE_AUDIENCE}


# ---------- Auth-protected MCP middleware ----------
class AuthenticatedMCPMiddleware:
    """
    ASGI middleware that validates JWT tokens before forwarding to the MCP app.
    Sets the principal in context for tools to access.
    """
    
    def __init__(self, app):
        self.app = app
    
    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        
        # Extract Authorization header
        headers = dict(scope.get("headers", []))
        auth_header = headers.get(b"authorization", b"").decode("utf-8")
        
        if not auth_header or not auth_header.lower().startswith("bearer "):
            response = _make_401_response("missing_token")
            await response(scope, receive, send)
            return
        
        token = auth_header.split(" ", 1)[1].strip()
        
        try:
            payload = jwt.decode(
                token,
                keys.public_pem,
                algorithms=["RS256"],
                issuer=PUBLIC_BASE_URL,
                audience=RESOURCE_AUDIENCE,
                options={"require": ["exp", "iss", "aud"]},
            )
            scope_str = payload.get("scope", "")
            scopes = [s for s in scope_str.split() if s]
            
            for req in REQUIRED_SCOPES:
                if req not in scopes:
                    response = _make_401_response("insufficient_scope")
                    await response(scope, receive, send)
                    return
            
            principal = Principal(
                sub=str(payload.get("sub", "unknown")),
                client_id=str(payload.get("client_id", "unknown")),
                scopes=scopes,
            )
            
            # Set principal in context and forward to MCP app
            token_ctx = current_principal.set(principal)
            try:
                await self.app(scope, receive, send)
            finally:
                current_principal.reset(token_ctx)
                
        except PyJWTError:
            response = _make_401_response("invalid_token")
            await response(scope, receive, send)
            return


# Mount MCP with auth middleware at root level
# The MCP streamable_http_app creates routes at /mcp internally
# FastAPI routes (OAuth, discovery) take priority over mounted apps
protected_mcp = AuthenticatedMCPMiddleware(mcp_asgi_app)
app.mount("/", protected_mcp)
