from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(frozen=True)
class Principal:
    sub: str
    client_id: str
    scopes: list[str]


current_principal: ContextVar[Principal | None] = ContextVar("current_principal", default=None)
