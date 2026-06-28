# 🐎 Shadowfax — Land / Lot / Home Discovery Agent

Shadowfax is an AI agent that helps you find the perfect piece of land or home by
going beyond price/beds/baths/acreage to the signals that actually matter for
land: **zoning, livestock & agricultural allowance, flood risk, soil &
agricultural capability, terrain, and ownership — including off-market parcels**
surfaced from public records.

It's built to be **cheap to run on your own money**: free public data first,
Claude **Sonnet 4.6** for reasoning with **Haiku 4.5** for cheap subtasks, prompt
caching, a Postgres-backed HTTP cache, and Railway scale-to-zero.

## What it can do

- **Parcel search & lookup** — Regrid (if a token is set, nationwide) or free
  county ArcGIS data; returns ownership for off-market discovery.
- **Zoning lookup** — county zoning layer + ordinance context from the knowledge base.
- **Livestock / ag-animal allowance** — verdict + constraints from zoning + ingested
  ordinances, with a web-search fallback.
- **Flood risk** (FEMA NFHL), **soil report** (USDA SSURGO), **terrain/elevation**
  (USGS), **demographics** (US Census ACS) — all free, nationwide, no config.
- **Web chat UI** with a live **Leaflet map** of results.
- **MCP server** so the same tools work in Claude Desktop and other MCP clients.

## Architecture

```
FastAPI (app/main.py)
  └─ /api/chat  → app/agent.py   manual Sonnet 4.6 tool-use loop (SSE streaming)
                   ├─ app/tools/*        parcels, zoning, livestock, federal, geo
                   ├─ app/clients/*      Anthropic + cached httpx
                   └─ app/rag/*          pgvector knowledge base (fastembed | Voyage)
web/                 chat UI + Leaflet map
data/counties.yaml   deep-dive county ArcGIS endpoints
app/mcp.py           MCP server exposing the same tools
```

## Quick start (local)

```bash
python -m venv .venv && source .venv/bin/activate
pip install .
cp .env.example .env       # set ANTHROPIC_API_KEY at minimum
python -m uvicorn app.main:app --reload
# open http://localhost:8000
```

Postgres is optional locally — without `DATABASE_URL` the HTTP cache falls back to
memory and the RAG knowledge base is disabled (everything else works). With
Postgres + pgvector you get persistent caching and the ordinance knowledge base.

### Configuration (`.env`)

| Variable | Required | Notes |
|---|---|---|
| `ANTHROPIC_API_KEY` | ✅ | Agent + subtasks |
| `DATABASE_URL` | – | Postgres w/ pgvector; enables cache + RAG |
| `REGRID_API_TOKEN` | – | Nationwide parcel/ownership data; else free county sources |
| `EMBEDDINGS` | – | `fastembed` (default, free) or `voyage` |
| `VOYAGE_API_KEY` | – | Only if `EMBEDDINGS=voyage` |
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

## Deploy to Railway

1. Add a **Postgres** service (use a pgvector-enabled template, e.g. "pgvector").
2. Add this repo as a service — it builds from the `Dockerfile` (`railway.json`).
3. Set env vars (`ANTHROPIC_API_KEY`, optionally `REGRID_API_TOKEN`,
   `PRIORITY_COUNTY`). `DATABASE_URL` is provided by the Postgres service.
4. Enable **serverless / scale-to-zero** to keep idle cost near zero.

On first use the agent downloads the small fastembed model (~100 MB) for the
knowledge base; subsequent runs are warm.

## Cost notes

- Free data sources are tried first; Regrid only when a token is set.
- External lookups are cached in Postgres (1-week TTL) so repeats don't re-bill APIs.
- Prompt caching on the system+tools prefix; Haiku handles cheap classification;
  `effort: medium` on the agent. Token usage is shown under the chat box.

> Automated zoning/livestock reads are a starting point — always confirm with the
> county before relying on them for a purchase.
