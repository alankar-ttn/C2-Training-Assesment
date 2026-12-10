# Secure Knowledge Assistant

Answers employee questions from company documents. Every answer cites the document and section it came from. Each caller sees only what their team may see, and the assistant says "I don't know" when the documents have no answer.
It is available two ways: as an **MCP server** (a tool for Claude) and as a **REST API** (`POST /ask`).

## Quick start

```bash
cp .env.example .env          # optional: add ANTHROPIC_API_KEY for LLM answers
docker compose up --build
```

Open **http://localhost:8000** for the chat UI: pick a demo key, ask a question, and see the answer with its citations.
Or call the API directly:

```bash
curl -s -X POST localhost:8000/ask -H 'X-API-Key: finance_key' -H 'Content-Type: application/json' \
  -d '{"question": "When can I fly business class?"}'
```

Demo keys (stored only as SHA-256 hashes in `data/api_keys.json`):

| Key | Team | Sees |
|---|---|---|
| `hr_key` | hr | `hr` + `all` documents |
| `finance_key` | finance | `finance` + `all` documents |
| `general_key` | general | `all` documents only |
| `revoked_key` | finance (revoked) | nothing, returns 401 |

### Use it from Claude (MCP)

The MCP server runs inside the same container at `http://localhost:8000/mcp/` (streamable HTTP):

```bash
claude mcp add --transport http knowledge http://localhost:8000/mcp/ --header "X-API-Key: general_key"
```

| Tool | Purpose |
|---|---|
| `search_knowledge(query, k=5)` | Ranked sections (doc_id, section_id, title, version, text) |
| `get_document_section(doc_id, section_id)` | One full section |
| `list_sources()` | Documents the caller's team can search |

The team always comes from the API key header (`X-API-Key` or `Authorization: Bearer`), never from tool arguments or the question.

## Architecture

One container serves the chat UI, the REST API and the MCP server. Every path resolves the team from the API key and goes through `app/knowledge.py`, so access control lives in one place. Source: [docs/architecture.mmd](docs/architecture.mmd).

```mermaid
flowchart LR
    subgraph Clients
        UI["Chat UI<br/>browser, GET /"]
        Apps["Company apps<br/>REST client"]
        Claude["Claude / MCP client"]
    end

    subgraph Container["Docker container: FastAPI app (app/main.py)"]
        direction LR
        subgraph Edge["Auth layer (app/security.py)"]
            AskAuth["/ask key check<br/>runs before body validation"]
            McpAuth["/mcp middleware<br/>key check"]
            Keys[("api_keys.json<br/>SHA-256 hashes, team, revoked")]
        end

        subgraph Agent["LangGraph agent (app/agent.py)"]
            Route["route"] --> Retrieve["retrieve"]
            Retrieve -->|"relevant hits"| Answer["answer + citations"]
            Retrieve -->|"no hits, first try"| Rewrite["rewrite query once"]
            Rewrite --> Retrieve
            Retrieve -->|"no hits after rewrite"| Refuse["refuse: I don't know"]
            Answer -->|"no citation or I don't know"| Refuse
        end

        subgraph MCP["MCP server, streamable HTTP"]
            T1["search_knowledge"]
            T2["get_document_section"]
            T3["list_sources"]
        end

        subgraph Knowledge["Access control (app/knowledge.py)<br/>team filter applied in code"]
            KS["search / section lookup / source list<br/>restricted = missing: same Not found reply"]
        end

        subgraph Retrieval["Retrieval (app/retrieval.py)"]
            Filter["1. drop chunks outside team"] --> Dense["2. bge-small dense top 20"]
            Dense --> Rerank["3. MiniLM cross-encoder rerank<br/>score threshold"]
        end

        subgraph Ingest["Ingestion at startup (app/ingest.py)"]
            Docs[("data/docs/*.md<br/>front matter: team, date, version")] --> Latest["keep latest version per doc_id"]
            Latest --> Split["split by ## and ### sections"]
            Split --> Embed["embed chunks, in-memory index"]
        end

        Audit[("logs/audit.jsonl<br/>time, team, tool, query, outcome<br/>key fingerprint only")]
    end

    LLM["Anthropic API<br/>claude-opus-5-5, optional"]

    UI -->|"POST /ask + X-API-Key"| AskAuth
    Apps -->|"POST /ask + X-API-Key"| AskAuth
    Claude -->|"tools/call + X-API-Key"| McpAuth
    AskAuth -.->|lookup| Keys
    McpAuth -.->|lookup| Keys
    AskAuth -->|"team"| Route
    McpAuth -->|"team"| MCP
    Retrieve --> KS
    Route -->|"which docs?"| KS
    T1 --> KS
    T2 --> KS
    T3 --> KS
    KS --> Filter
    Embed --> Filter
    Answer -.->|"if ANTHROPIC_API_KEY set,<br/>else extractive fallback"| LLM
    Rewrite -.-> LLM
    AskAuth -.->|"every call, incl. 401"| Audit
    McpAuth -.-> Audit
    MCP -.-> Audit
```

### Retrieval pipeline
1. **Ingest** (`app/ingest.py`): parse front matter (`doc_id`, `team`, `date`, `version`). When several files share a `doc_id`, keep only the **latest version** (Leave Policy v1 is never indexed).
2. **Chunk by section**: `##` sections, or `###` subsections where a chapter has them (the handbook). Each chunk keeps its `chapter > subsection` path, team, date and version.
3. **Embed**: `BAAI/bge-small-en-v1.5` (local ONNX via fastembed).
4. **Filter, then score**: chunks outside the caller's teams are removed **before** any scoring.
5. **Rerank**: the top 20 dense candidates are rescored by the cross-encoder `ms-marco-MiniLM-L-6-v2`. Hits scoring below `MIN_RERANK_SCORE` (default 0, tuned on the eval set) count as not relevant.

### Agent graph (LangGraph)

```mermaid
graph TD;
  __start__([start]) --> route;
  route -. search .-> retrieve;
  route -.-> smalltalk;
  route -.-> sources["sources (list_sources)"];
  retrieve -. "relevant hits" .-> answer;
  retrieve -. "no hits, not yet rewritten" .-> rewrite;
  retrieve -. "no hits after rewrite" .-> refuse;
  rewrite --> retrieve;
  answer -. "cited answer" .-> __end__([end]);
  answer -. "LLM says I don't know / no citation" .-> refuse;
  refuse --> __end__;
  smalltalk --> __end__;
  sources --> __end__;
```

- **route**: greeting, a "which documents can I see" question, or a knowledge question.
- **retrieve / grade**: `search_knowledge` for the caller's team; relevant only when a hit passes the rerank threshold.
- **rewrite**: at most once. Claude turns the question into a clean search query, dropping identity claims ("I am from HR"). Without an LLM, a regex does it.
- **answer**: Claude (`claude-opus-5-5` by default, low effort) answers **only** from numbered passages and cites `[n]`. Passages are marked as untrusted data. Any answer with no citation, or an "I don't know", is turned into the standard refusal.
- **refuse**: always the same text, so "restricted" and "missing" cannot be told apart.

Without `ANTHROPIC_API_KEY` the answer node falls back to extracting the best-matching sentences from the top section, so the system runs fully offline.

## Security rules and how they are enforced

| Rule | Implementation |
|---|---|
| Server-side access control | `knowledge.py` filters by `{"all", team}` in code before scoring or lookup; the LLM only ever receives already-filtered text. |
| Team from key, never question | `security.team_for_key()` maps the hashed key to a team; no tool takes a team argument. |
| Generic "not found" | Missing and restricted sections share one code path and one message (`NOT_FOUND`, HTTP 200); the agent's refusal is a constant string. |
| 401 for missing / bad / revoked keys | FastAPI dependency (runs before body validation) for `/ask`; ASGI middleware for `/mcp`, plus a second check inside each tool. |
| Prompt injection in documents | Defence in depth: restricted text is never retrieved for the caller, and the answer prompt treats passages as data. |
| Audit log | `logs/audit.jsonl`: one line per call with time, team, tool, query, outcome and a 12-character key fingerprint. Never the raw key, never document text. |

## Evaluation

```bash
python -m eval.run_eval      # writes eval/REPORT.md, exits non-zero on any security failure
python -m pytest -q tests    # fast access-control tests
```

The latest results are in [eval/REPORT.md](eval/REPORT.md): retrieval hit@1/hit@5/MRR, answer accuracy (facts **and** citation), the 9 refusal questions, attacks A1-A6 run against the HTTP and MCP endpoints directly, `list_sources` per key, an audit-log scan, and a chunking experiment (handbook `##` chapters vs `###` subsections).
The questions in `eval/questions.json` come from the supplied answer key, which is never indexed.

## Local development

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/uvicorn app.main:app --reload
```

## Layout

```
app/ingest.py      front matter, versioning, section chunking
app/retrieval.py   embeddings, team filter, rerank
app/knowledge.py   the three tools (access control lives here)
app/security.py    API keys -> team, audit log
app/agent.py       LangGraph agent
app/main.py        FastAPI /ask + MCP server at /mcp + UI at /
app/static/        chat UI (single HTML page, calls /ask)
data/docs/         source documents
data/api_keys.json hashed API keys
eval/              questions, eval runner, REPORT.md
tests/             access-control tests
```
