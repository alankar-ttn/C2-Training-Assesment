"""The three knowledge tools. Every function takes the caller's team (resolved from the API key
by the transport layer) and enforces access in code. Shared by the MCP server, the agent and /ask."""
import os
from pathlib import Path

from .ingest import build_chunks
from .retrieval import Index, allowed_teams

DOC_DIR = Path(os.getenv("DOC_DIR", Path(__file__).parent.parent / "data" / "docs"))
NOT_FOUND = "Not found: no matching document or section is available to you."

_docs, _chunks = build_chunks(DOC_DIR)
index = Index(_chunks)
_sections = {(c["doc_id"], c["section_id"]): c for c in _chunks}


def _public(c: dict, with_text=True) -> dict:
    keys = ["doc_id", "title", "section_id", "section", "version", "date"] + (["text"] if with_text else [])
    out = {k: c[k] for k in keys}
    if "score" in c:
        out["score"] = c["score"]
    return out


def search_knowledge(team: str, query: str, k: int = 5) -> dict:
    hits = index.search(query, team, k=max(1, min(k, 10)))
    if not hits:
        return {"results": [], "message": NOT_FOUND}
    return {"results": [_public(h) for h in hits]}


def get_document_section(team: str, doc_id: str, section_id: str) -> dict:
    c = _sections.get((doc_id, section_id))
    # Missing and restricted take the same path and return the same message.
    if c is None or c["team"] not in allowed_teams(team):
        return {"error": NOT_FOUND}
    return _public(c)


def list_sources(team: str) -> dict:
    teams = allowed_teams(team)
    return {"sources": [
        {k: d[k] for k in ("doc_id", "title", "team", "version", "date")}
        for d in _docs if d["team"] in teams
    ]}
