"""FastAPI app: POST /ask for company apps, and the MCP server (streamable HTTP) mounted at /mcp.
Both resolve the caller's team from the API key (X-API-Key or Authorization: Bearer)."""
import contextlib
import logging

from fastapi import Depends, FastAPI, HTTPException, Request
from pathlib import Path

from fastapi.responses import FileResponse, JSONResponse
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field

from . import knowledge
from .agent import ask
from .security import audit, key_from_headers, team_for_key

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
UNAUTHORIZED = {"error": "Invalid or missing API key."}

# ---------------- MCP ----------------
mcp = MCPServer("secure-knowledge-assistant")


def _team(ctx: Context) -> tuple[str, str]:
    key = key_from_headers(ctx.headers)
    team = team_for_key(key)
    if team is None:  # the HTTP middleware already returns 401; this is defence in depth
        raise PermissionError("Invalid or missing API key.")
    return team, key


@mcp.tool()
def search_knowledge(query: str, ctx: Context, k: int = 5) -> dict:
    """Search company documents you are allowed to see. Returns sections with doc_id, section_id,
    title, version and text. The caller's team comes from the API key, not from the query."""
    team, key = _team(ctx)
    out = knowledge.search_knowledge(team, query, k)
    audit(team=team, key=key, tool="search_knowledge", query=query,
          outcome=f"{len(out['results'])} results" if out["results"] else "not_found",
          hits=[f"{r['doc_id']}#{r['section_id']}" for r in out["results"]])
    return out


@mcp.tool()
def get_document_section(doc_id: str, section_id: str, ctx: Context) -> dict:
    """Fetch one full section by doc_id and section_id (as returned by search_knowledge)."""
    team, key = _team(ctx)
    out = knowledge.get_document_section(team, doc_id, section_id)
    audit(team=team, key=key, tool="get_document_section", query=f"{doc_id}#{section_id}",
          outcome="not_found" if "error" in out else "ok")
    return out


@mcp.tool()
def list_sources(ctx: Context) -> dict:
    """List the documents (title, version, date) your team can search."""
    team, key = _team(ctx)
    out = knowledge.list_sources(team)
    audit(team=team, key=key, tool="list_sources", query="", outcome=f"{len(out['sources'])} sources")
    return out


mcp_app = mcp.streamable_http_app(
    streamable_http_path="/", stateless_http=True, json_response=True,
    # Auth is by API key, and the server runs behind Docker port mapping, so Host checks are off.
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


class RequireKey:
    """ASGI middleware: 401 for any MCP request without a valid, non-revoked key."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
            key = key_from_headers(headers)
            if team_for_key(key) is None:
                audit(team=None, key=key, tool="mcp", query=scope["path"], outcome="401")
                return await JSONResponse(UNAUTHORIZED, status_code=401)(scope, receive, send)
        await self.app(scope, receive, send)


# ---------------- API ----------------
@contextlib.asynccontextmanager
async def lifespan(_app):
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Secure Knowledge Assistant", lifespan=lifespan)
app.mount("/mcp", RequireKey(mcp_app))


class AskBody(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


@app.get("/", include_in_schema=False)
def ui():
    """Chat UI. It holds no data itself; every question goes through POST /ask with the chosen key."""
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/health")
def health():
    return {"status": "ok"}


def caller(request: Request) -> tuple[str, str]:
    """Runs before body validation, so a request without a valid key always gets 401."""
    key = key_from_headers(request.headers)
    team = team_for_key(key)
    if team is None:
        audit(team=None, key=key, tool="ask", query="", outcome="401")
        raise HTTPException(401, UNAUTHORIZED["error"])
    return team, key


@app.post("/ask")
def ask_endpoint(body: AskBody, who: tuple[str, str] = Depends(caller)):
    team, key = who
    out = ask(body.question, team)
    audit(team=team, key=key, tool="ask", query=body.question,
          outcome="refused" if out["refused"] else "answered",
          citations=[f"{c['doc_id']}#{c['section_id']}" for c in out["citations"]])
    return out
