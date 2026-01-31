from __future__ import annotations

import os
from typing import Any

import httpx

from app.auth_context import current_principal
from app.notes_store import add_note as _add_note
from app.notes_store import list_notes as _list_notes


# Default to NVIDIA DGX Spark Ollama instance
# See: https://medium.com/@dorangao/getting-started-with-nvidia-dgx-spark-open-webui-comfyui-setup-guide-ba3eb902f2c3
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://192.168.86.201:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "nemotron-3-nano:30b")


async def ollama_chat(
    prompt: str, system: str | None = None, temperature: float = 0.2
) -> str:
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    async with httpx.AsyncClient(timeout=120) as client:
        r = await client.post(
            f"{OLLAMA_BASE_URL}/api/chat",
            json={
                "model": OLLAMA_MODEL,
                "messages": messages,
                "stream": False,
                "options": {"temperature": float(temperature)},
            },
        )
        r.raise_for_status()
        data = r.json()
        return data["message"]["content"]


def whoami() -> dict[str, Any]:
    p = current_principal.get()
    return {
        "authenticated": p is not None,
        "sub": p.sub if p else None,
        "client_id": p.client_id if p else None,
        "scopes": p.scopes if p else [],
    }


def list_notes() -> dict[str, Any]:
    p = current_principal.get()
    if not p:
        return {"notes": []}
    return {"sub": p.sub, "notes": _list_notes(p.sub)}


def add_note(text: str) -> dict[str, Any]:
    p = current_principal.get()
    if not p:
        return {"error": "not_authenticated"}
    return {"sub": p.sub, "note": _add_note(p.sub, text)}


async def nemotron_answer(prompt: str) -> dict[str, Any]:
    """
    Convenience tool: answer using Nemotron via Ollama.
    (This is not required for MCP, but it's handy for debugging that Ollama is reachable.)
    """
    text = await ollama_chat(prompt)
    return {"model": OLLAMA_MODEL, "answer": text}
