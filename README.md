# 🐎 Shadowfax: a personal home-search agent

Shadowfax is an AI agent you chat with about anything in your home search. It
remembers your household (jobs, finances, budget, goals, must-haves like "we want
to keep pigs") across conversations, and helps you through buying an existing
home or buying land and building one.

The land tools go beyond price, beds and baths to **zoning, livestock and
agricultural allowance, flood risk, soil, terrain and ownership**, including
off-market parcels from public records.

**Status:** Phase 1 of the [roadmap](docs/ROADMAP.md) is built: login, saved
conversations, and a persistent household profile the agent keeps up to date.
Next up are affordability and financing, listing search with alerts, commute
and area comparison, buy/build process guidance, and builder research.

## What it can do today

- **Remembers you.** The agent records facts as you mention them into a
  structured household profile (people and jobs, finances, goals, criteria,
  places, journey stage, open questions) plus freeform notes. Every change is
  logged with when and why. You can see and edit the profile in the side panel.
- **Saved conversations.** Pick up any past conversation; the agent always sees
  the latest profile.
- **Land research.** Parcel search and lookup (county assessor data, or
  Regrid), zoning from county zoning layers with ordinance links, livestock
  allowance (researches the actual ordinance on the web and caches the
  answer), FEMA flood, USDA soil, elevation and slope, Census demographics,
  and web search. Results show on a map.
- **Household login.** Magic-link email sign-in. Everyone on the allow-list
  shares one household profile.

## Architecture

```
FastAPI (app/main.py)        auth, chat (SSE), profile/notes/conversation APIs
  app/agent.py               main agent: loads transcript + profile, runs the loop
  app/specialists/base.py    shared tool-use loop (main agent + future specialists)
  app/memory/                profile model + patch logic, Postgres store
  app/auth.py                magic links (Resend) + cookie sessions
  app/tools/*                memory tools + land/data tools
  app/rag/*                  pgvector ordinance knowledge base (optional)
web/                         chat UI, profile/notes panels, Leaflet map
app/mcp.py                   MCP server exposing the data tools
```

Each conversation is stored as the exact API transcript and replayed
append-only, so prompt caching keeps working across turns. When the profile
changes, the agent gets a fresh snapshot as a mid-conversation system message.

## Quick start (local)

```bash
docker compose up -d db                 # Postgres + pgvector on :5432
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env                    # set ANTHROPIC_API_KEY and ALLOWED_EMAILS
python -m uvicorn app.main:app --reload
# open http://localhost:8000. With DEV_LOGIN=true the sign-in link is shown on the page.
```

### Tests

```bash
pytest                                                   # pure tests only
TEST_DATABASE_URL=postgresql://... pytest                # + DB/API tests (scratch DB, gets truncated)
pytest -m live                                           # hit the real public data services
```

The API tests drive the full agent loop with a scripted fake Anthropic client,
so they don't call the API.

### Configuration (`.env`)

| Variable | Required | Notes |
|---|---|---|
| `ANTHROPIC_API_KEY` | ✅ | Agent + subtasks |
| `DATABASE_URL` | ✅ | Postgres. pgvector optional (enables the ordinance knowledge base) |
| `ALLOWED_EMAILS` | ✅ in prod | Who can sign in; they share one household. Empty = anyone, own household each |
| `APP_BASE_URL` | ✅ in prod | Public URL, used in sign-in links. `https://` turns on secure cookies |
| `RESEND_API_KEY`, `EMAIL_FROM` | ✅ in prod | Sends the sign-in emails |
| `DEV_LOGIN` | – | Local only: show the sign-in link instead of emailing it |
| `AGENT_MODEL` / `SUBTASK_MODEL` / `AGENT_EFFORT` | – | Default `claude-sonnet-5-5` / `claude-haiku-5-5` / `medium` |
| `CENSUS_API_KEY` | – | Free key from api.census.gov/data/key_signup.html; enables the demographics tool |
| `REGRID_API_TOKEN` | – | Nationwide parcel/ownership data; else free county sources |
| `EMBEDDINGS`, `VOYAGE_API_KEY` | – | `fastembed` (default, free) or `voyage` |
| `PRIORITY_COUNTY` | – | Your deep-dive area (wire endpoints in `data/counties.yaml`) |

### Deep-dive area: Utah (Heber Valley / Wasatch + Salt Lake)

Out of the box, `data/counties.yaml` wires Utah parcels via UGRC's statewide LIR
service (Wasatch and Salt Lake configured; any UT county is a one-line copy using
the `Parcels_<County>_LIR` pattern). Utah LIR provides parcel id, address, acreage,
property class, and market value — but **no owner or zoning column**, so:

- **Off-market ownership in Utah needs `REGRID_API_TOKEN`** (LIR omits owner).
- **Zoning** is answered via the `web_search` tool + the RAG knowledge base —
  ingest the relevant municipal/county code (below).

For counties outside Utah, follow the template in `data/counties.yaml`. Federal
tools (flood/soil/terrain/demographics) need no configuration anywhere.

### Loading ordinances into the knowledge base (for livestock/zoning answers)

```bash
python -m app.rag.ingest ./my_docs --county "Wasatch County, UT" \
  --topic livestock --source "Wasatch County Land Use Code"
```
(Requires `DATABASE_URL` with pgvector.)

### MCP server

```bash
python -m app.mcp        # stdio MCP server exposing the data tools
```

The MCP server exposes the stateless land tools only; memory tools need a
signed-in household.

## Deploy to Railway

1. Add a **Postgres** service (a pgvector-enabled template, e.g. "pgvector").
2. Add this repo as a service. It builds from the `Dockerfile` (`railway.json`).
3. Set `ANTHROPIC_API_KEY`, `ALLOWED_EMAILS`, `APP_BASE_URL` (your Railway
   domain), `RESEND_API_KEY` and `EMAIL_FROM` (a Resend-verified domain), and
   optionally `REGRID_API_TOKEN` and `PRIORITY_COUNTY`. `DATABASE_URL` comes
   from the Postgres service.
4. Serverless / scale-to-zero keeps idle cost near zero.

## Cost notes

- Free data sources first; Regrid only when a token is set.
- External lookups are cached in Postgres (1-week TTL).
- The system prompt, tools and conversation so far are prompt-cached; the
  agent runs at `effort: medium`. Token usage is shown under the chat box.
- Server-side refusal fallback is enabled on the agent model.

> Automated zoning/livestock reads are a starting point. Always confirm with the
> county before relying on them for a purchase.
