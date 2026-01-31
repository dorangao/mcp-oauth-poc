from __future__ import annotations

import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

DATA_DIR = Path("data")
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "oauth.db"


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    with _conn() as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS oauth_clients (
              client_id TEXT PRIMARY KEY,
              client_name TEXT,
              redirect_uris TEXT,
              scope TEXT,
              created_at INTEGER
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS auth_codes (
              code TEXT PRIMARY KEY,
              client_id TEXT,
              redirect_uri TEXT,
              code_challenge TEXT,
              scope TEXT,
              sub TEXT,
              expires_at INTEGER
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS refresh_tokens (
              token TEXT PRIMARY KEY,
              client_id TEXT,
              scope TEXT,
              sub TEXT,
              expires_at INTEGER
            )
            """
        )


def register_client(client_name: str, redirect_uris: list[str], scope: str) -> dict[str, Any]:
    client_id = "mcp_" + secrets.token_urlsafe(18)
    with _conn() as con:
        con.execute(
            "INSERT INTO oauth_clients(client_id, client_name, redirect_uris, scope, created_at) "
            "VALUES(?,?,?,?,?)",
            (client_id, client_name, ",".join(redirect_uris), scope, int(time.time())),
        )
    return {
        "client_id": client_id,
        "client_name": client_name,
        "redirect_uris": redirect_uris,
        "scope": scope,
    }


def get_client(client_id: str) -> dict[str, Any] | None:
    with _conn() as con:
        row = con.execute(
            "SELECT * FROM oauth_clients WHERE client_id=?", (client_id,)
        ).fetchone()
        if not row:
            return None
        return {
            "client_id": row["client_id"],
            "client_name": row["client_name"],
            "redirect_uris": row["redirect_uris"].split(",") if row["redirect_uris"] else [],
            "scope": row["scope"] or "",
        }


def create_auth_code(
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    scope: str,
    sub: str,
    ttl_seconds: int = 300,
) -> str:
    code = secrets.token_urlsafe(32)
    expires_at = int(time.time()) + ttl_seconds
    with _conn() as con:
        con.execute(
            """
            INSERT INTO auth_codes(code, client_id, redirect_uri, code_challenge, scope, sub, expires_at)
            VALUES(?,?,?,?,?,?,?)
            """,
            (code, client_id, redirect_uri, code_challenge, scope, sub, expires_at),
        )
    return code


def pop_auth_code(code: str) -> dict[str, Any] | None:
    with _conn() as con:
        row = con.execute("SELECT * FROM auth_codes WHERE code=?", (code,)).fetchone()
        if not row:
            return None
        con.execute("DELETE FROM auth_codes WHERE code=?", (code,))
    if int(row["expires_at"]) < int(time.time()):
        return None
    return dict(row)


def create_refresh_token(
    client_id: str, scope: str, sub: str, ttl_seconds: int = 30 * 24 * 3600
) -> str:
    token = secrets.token_urlsafe(32)
    expires_at = int(time.time()) + ttl_seconds
    with _conn() as con:
        con.execute(
            "INSERT INTO refresh_tokens(token, client_id, scope, sub, expires_at) VALUES(?,?,?,?,?)",
            (token, client_id, scope, sub, expires_at),
        )
    return token


def pop_refresh_token(token: str) -> dict[str, Any] | None:
    with _conn() as con:
        row = con.execute(
            "SELECT * FROM refresh_tokens WHERE token=?", (token,)
        ).fetchone()
        if not row:
            return None
        con.execute("DELETE FROM refresh_tokens WHERE token=?", (token,))
    if int(row["expires_at"]) < int(time.time()):
        return None
    return dict(row)
