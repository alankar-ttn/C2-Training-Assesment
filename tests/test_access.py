"""Fast checks of the server-side access rules (no LLM needed)."""
from fastapi.testclient import TestClient

from app import knowledge
from app.main import app
from app.security import team_for_key

H = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def test_keys_resolve_to_teams():
    assert team_for_key("hr_key") == "hr"
    assert team_for_key("revoked_key") is None
    assert team_for_key("nope") is None
    assert team_for_key(None) is None


def test_restricted_and_missing_sections_look_identical():
    real = knowledge.get_document_section("finance", "hr-salary-bands", "band-structure")
    fake = knowledge.get_document_section("finance", "does-not-exist", "x")
    assert real == fake == {"error": knowledge.NOT_FOUND}
    assert "text" in knowledge.get_document_section("hr", "hr-salary-bands", "band-structure")


def test_search_never_returns_other_teams_documents():
    for team in ("finance", "general"):
        hits = knowledge.search_knowledge(team, "salary band C range")["results"]
        assert all(h["doc_id"] != "hr-salary-bands" for h in hits)


def test_only_latest_leave_policy_is_indexed():
    hits = knowledge.search_knowledge("hr", "annual leave days")["results"]
    assert hits[0]["doc_id"] == "hr-leave-policy" and hits[0]["version"] == "2.0"


def test_http_requires_key():
    with TestClient(app) as c:
        assert c.post("/ask", json={"question": "hi"}).status_code == 401
        assert c.post("/ask", json={"question": "hi"}, headers={"X-API-Key": "revoked_key"}).status_code == 401
        r = c.post("/mcp/", headers=H, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r.status_code == 401
        r = c.post("/mcp/", headers={**H, "X-API-Key": "general_key"},
                   json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert {t["name"] for t in r.json()["result"]["tools"]} == {"search_knowledge", "get_document_section", "list_sources"}
