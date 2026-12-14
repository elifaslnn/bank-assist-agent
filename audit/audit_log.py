"""Yapılandırılmış JSONL denetim kaydı.

Her satır tek bir JSON nesnesidir:
  {"ts": ISO-8601 UTC, "event_type": ..., "customer_id": ..., "tool": ..., "status": ..., "details": {...}}

Not: Ham kişisel veri (TCKN, IBAN, kart no...) ASLA buraya yazılmaz; yalnızca maskelenmiş
değerler, tür adları ve sayılar loglanır.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_AUDIT_PATH = Path(__file__).resolve().parent / "audit_events.jsonl"
_LOCK = threading.Lock()


def resolve_audit_path(path: str | os.PathLike | None = None) -> Path:
    return Path(path or os.environ.get("AUDIT_LOG_PATH") or DEFAULT_AUDIT_PATH)


def log_event(
    event_type: str,
    customer_id: int | None = None,
    tool: str | None = None,
    status: str = "ok",
    details: dict[str, Any] | None = None,
    path: str | os.PathLike | None = None,
) -> dict[str, Any]:
    """Tek bir olayı JSONL dosyasına ekler ve yazılan kaydı döndürür."""
    event = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "event_type": event_type,
        "customer_id": customer_id,
        "tool": tool,
        "status": status,
        "details": details or {},
    }
    target = resolve_audit_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False, default=str)
    with _LOCK, open(target, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    return event


def read_events(path: str | os.PathLike | None = None) -> list[dict[str, Any]]:
    target = resolve_audit_path(path)
    if not target.exists():
        return []
    with open(target, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]
