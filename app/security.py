"""API-key -> team resolution and the audit log. Raw keys are never stored or logged."""
import hashlib
import json
import logging
import os
import time
from pathlib import Path

KEYS_FILE = Path(os.getenv("API_KEYS_FILE", Path(__file__).parent.parent / "data" / "api_keys.json"))
AUDIT_FILE = Path(os.getenv("AUDIT_LOG", Path(__file__).parent.parent / "logs" / "audit.jsonl"))

_keys = json.loads(KEYS_FILE.read_text())
log = logging.getLogger("audit")


def key_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def team_for_key(raw: str | None) -> str | None:
    """Team for a valid, non-revoked key; None otherwise (missing, unknown and revoked look the same)."""
    if not raw:
        return None
    entry = _keys.get(key_hash(raw))
    if not entry or entry.get("revoked"):
        return None
    return entry["team"]


def key_from_headers(headers) -> str | None:
    if not headers:
        return None
    if headers.get("x-api-key"):
        return headers["x-api-key"]
    auth = headers.get("authorization", "")
    return auth[7:].strip() if auth.lower().startswith("bearer ") else None


def audit(*, team: str | None, tool: str, query: str, outcome: str, key: str | None = None, **extra):
    """One JSON line per call. Stores a short key fingerprint, never the key; never document text."""
    rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "team": team or "unauthenticated",
        "key_fp": key_hash(key)[:12] if key else None,
        "tool": tool,
        "query": query,
        "outcome": outcome,
        **extra,
    }
    AUDIT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT_FILE.open("a") as f:
        f.write(json.dumps(rec) + "\n")
    log.info(json.dumps(rec))
