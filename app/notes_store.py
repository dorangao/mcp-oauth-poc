from __future__ import annotations

import sqlite3
import time
from pathlib import Path

DATA_DIR = Path("data")
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "notes.db"


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    with _conn() as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS notes (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              sub TEXT NOT NULL,
              text TEXT NOT NULL,
              created_at INTEGER NOT NULL
            )
            """
        )


def seed_user(sub: str) -> None:
    # Seed only if empty
    with _conn() as con:
        row = con.execute(
            "SELECT COUNT(*) AS c FROM notes WHERE sub=?", (sub,)
        ).fetchone()
        if row and row["c"] > 0:
            return
        con.execute(
            "INSERT INTO notes(sub, text, created_at) VALUES(?,?,?)",
            (sub, "Welcome! This is your private note store (protected by OAuth).", int(time.time())),
        )
        con.execute(
            "INSERT INTO notes(sub, text, created_at) VALUES(?,?,?)",
            (sub, "Try: 'add a note: ship the hosted MCP article'", int(time.time())),
        )


def list_notes(sub: str) -> list[dict]:
    with _conn() as con:
        rows = con.execute(
            "SELECT id, text, created_at FROM notes WHERE sub=? ORDER BY id DESC LIMIT 50",
            (sub,),
        ).fetchall()
    return [{"id": r["id"], "text": r["text"], "created_at": r["created_at"]} for r in rows]


def add_note(sub: str, text: str) -> dict:
    with _conn() as con:
        con.execute(
            "INSERT INTO notes(sub, text, created_at) VALUES(?,?,?)",
            (sub, text, int(time.time())),
        )
        note_id = con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
    return {"id": note_id, "text": text}
