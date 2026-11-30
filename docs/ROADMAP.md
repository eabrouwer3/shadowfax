# Shadowfax v2 — a personal AI "buyer's agent" that remembers everything

## Context
Today Shadowfax is a **stateless land-scouting chat**: FastAPI + a Sonnet tool-use loop (`app/agent.py`)
over parcel/zoning/livestock/flood/soil/terrain/census tools (`app/tools/*`), a Leaflet map UI, and an
MCP server. It was never deployed. It forgets everything between messages, has no listings, no money
math, and no notion of where you are in the buying process.

Goal: rebuild it into a buyer's agent you can talk to about anything in your search. It should keep a
living profile of your goals, budget, finances, jobs and must-haves (like "pigs allowed"). It should run
your searches on a schedule and tell you about new matches, work out what you can afford and how to
finance it, compare multiple areas, and walk you through buying an existing home **or** building one.

Decisions so far: household-first (simple login, user-scoped data so it could become a product), finances
entered through chat (no Plaid), and alerts by **email digest + in-app inbox**. The structure is **one main agent you chat with plus
specialist sub-agents** that do the deep research. For builders, lenders and agents, the agent **drafts
messages and you send them** yourself. Architecture and engineering design are deferred; for now the
agent only walks you through that part of the process.

The answer to "is it too much?" is no. Most of it is the same pattern repeated: **persistent memory +
more tools + a background job**. The one hard external dependency is **listings data** (see below).
Everything else uses free public data or deterministic math.

---

## Listings data: the honest answer

**How Zillow, Redfin and Realtor.com get it.** MLS data belongs to ~500 regional MLSs, which are owned by
Realtor associations. Only licensed brokers who are MLS members (or vendors those brokers authorize) get
feeds, under one of three licenses:
- **IDX**: public display.
- **VOW**: logged-in clients, more fields.
- **Broker back-office**: internal use.

Redfin *is* a brokerage. Realtor.com is run by Move under NAR's blessing. Zillow became a licensed
brokerage and signs feed deals MLS by MLS. In Utah, UtahRealEstate.com (URE) serves data only through
its RESO Web API, only to members or approved vendors, for a recurring fee. Utah is also a
**non-disclosure state**, so sold prices are not in IDX feeds.

**Getting MLS data yourself requires one of these:**
1. **Get a real-estate license.** Utah requires a pre-license course and exam, plus hanging your license
   with a brokerage. You then pay association and MLS dues, and URE approves your use. This is real money
   and time, but it's legitimate, and you'd also earn buyer-agent commission on your own purchase.
2. **Partner with a licensed agent or broker** who authorizes a vendor feed or IDX feed for you. A VOW
   feed fits "logged-in client" use exactly.
3. **Use a reseller API** (Repliers, SimplyRETS, etc.). These still require an MLS-authorized agent on the
   account, so they're really option 2.

**Free and cheap options to start with just you:**
| Source | Cost | Notes |
|---|---|---|
| **Portal alert emails** (Zillow/Redfin/Realtor/LandWatch saved searches → forwarded to a Resend inbound address) | Free | Best free coverage, near real-time, legally clean because they're your own alerts. The agent parses and scores them. |
| **RentCast API** sale listings | Free for 50 requests/mo; paid ≈ $74/mo | Structured on-demand search. 50/mo is enough for a few saved searches checked weekly. |
| **`web_search`** (already wired) | Pennies per search | Ad-hoc discovery, land sites, FSBO, builder inventory. |
| **Off-market parcels** (existing parcel tools + Regrid) | Free / Regrid paid | Already built. Land with no listing at all. |

Scraping portals directly breaks their terms of service and is brittle, so it's **out**.

**Plan:** build a pluggable `ListingProvider` interface and ship **email ingestion + RentCast free tier**
first. A VOW/IDX provider can be added later without touching the agent.

---

## Architecture (evolves the existing code, doesn't replace it)

```
FastAPI (app/main.py)
 ├─ auth: magic-link email (Resend) → users ∈ household
 ├─ /api/chat → app/agent.py   tool loop, now with persisted conversations + profile memory
 ├─ /api/profile, /api/searches, /api/inbox, /api/journey   (UI panels)
 ├─ /webhooks/inbound-email    portal alert emails → listings
 └─ worker (Railway cron service, same image): run saved searches → score → inbox → email digest
app/memory/   profile + notes store, profile summarizer
app/finance/  pure-Python affordability & loan math (unit-tested, no LLM)
app/listings/ provider interface: rentcast.py, email_ingest.py, (future) reso.py
app/journey/  buy / build playbooks (stages + checklists as data)
app/tools/    existing land tools + new tools registered in registry.py
```

### Agent structure: one main agent plus specialist sub-agents
- **Main agent** (`app/agent.py`) is the only one you chat with. Each turn it loads:
  - A static, cached core prompt.
  - The profile summary.
  - A **stage pack**: extra instructions and a tool subset for the current journey stage, from `app/journey/stages/*.md`. This keeps the prompt small.
- **Specialists** (`app/specialists/`) are each exposed to the main agent as a single tool. Each runs its own short tool loop with a focused prompt and tools (most on the subtask model) and returns a compact structured result. The research stays out of the main conversation.
  - `property_analyst`: full workup of one address or listing (`evaluate_property`).
  - `finance_analyst`: affordability scenarios, loan program fit, construction-loan rules.
  - `builder_scout`: find, vet and summarize builders for an area or style.
  - `market_watcher`: the worker pipeline that scores new listings against saved searches.
- All of them read and write the same Postgres memory. Specialists don't keep their own memory.
- A shared `run_subagent(prompt, tools, model, schema)` helper in `app/specialists/base.py` replaces the loop in `agent.py`. The main loop and every specialist reuse it.

### Memory: the core of "keeps track of everything"
New Postgres tables, bootstrapped in `app/db.py` next to the existing `http_cache` and `kb_chunks`:
- `households`, `users`, `sessions`
- `profiles`: one JSONB doc per household, validated by Pydantic. Sections:
  - `people` (jobs, work locations, remote/hybrid days)
  - `finances` (income, savings, debts, credit band, down-payment sources)
  - `goals` (timeline, buy vs build, why)
  - `must_haves` / `nice_to_haves` / `deal_breakers`, including land use like livestock types, acreage, outbuildings, wells/septic
  - `locations` (candidate areas + reasons)
  - `journey_stage`
- `profile_changes`: an audit log of each field, old value, new value, the source message, and timestamp. This lets you ask "when did I say my budget was X?" and correct things.
- `notes`: freeform facts that don't fit the schema
- `conversations`, `messages`: full history is persisted, and chat sends only a `conversation_id`
- `saved_searches`: structured criteria + a natural-language intent + cadence
- `listings`: normalized and deduped by address + source id, with raw payload
- `matches`: listing × search, score, reasons, red flags, seen/dismissed state
- `inbox_items`

**How the agent uses memory.** The system prompt has two parts:
1. A **static cached prefix**: persona, tools, playbooks.
2. A **per-turn profile block**: a compact rendering of the profile, the current journey stage, and open tasks.

The agent updates memory itself through tools like `profile_update`, which takes a JSON-patch-like list
of `{path, value, reason}`. The prompt tells it to capture new facts proactively and to confirm big
changes such as budget. Long conversations are summarized into `notes` by the subtask model. The profile
is also editable in a UI panel, so the user always sees what it "knows."

### New tools (added to `app/tools/registry.py` alongside the existing 9)
| Tool | What it does |
|---|---|
| `profile_get`, `profile_update`, `note_add` | Read and write memory. |
| `affordability` | Deterministic engine in `app/finance/`. Computes max price at a target DTI (front-end and back-end), and monthly PITI with property tax by county, insurance, PMI and HOA. Supports down-payment scenarios, cash-to-close, and stress tests at rate +1%. Returns a table the agent explains. |
| `mortgage_rates` | Current benchmark rates from FRED (`MORTGAGE30US`, `MORTGAGE15US`; free API key), cached daily. |
| `loan_programs` | Eligibility screen against the profile: Conventional, FHA, VA, USDA (incl. rural eligibility by location), state/local DPA (Utah Housing Corp), land loans, construction-to-permanent, one-time-close. Program rules live as data plus a RAG fallback to web_search for limits like county loan limits. |
| `listing_search` | Fans out through `ListingProvider`s and returns normalized listings. Results go on the map. |
| `evaluate_property` | Composite evaluation of an address or listing. Reuses existing `parcel_lookup`, `zoning_lookup`, `livestock_allowed` (any animal from must-haves), `flood_risk`, `soil_report`, `terrain`, plus commute and affordability. Returns a scorecard against the profile with red flags. |
| `saved_search_create/update/list/pause` | The agent turns "let me know if a 5-acre place allowing pigs near Heber under $900k shows up" into stored criteria plus intent. |
| `commute` | Drive time from a property to each person's work location. Uses OSRM's public demo server initially and is swappable to OpenRouteService (free key). Also weights hybrid days. |
| `compare_areas` | Side-by-side for candidate locations: census income and home values (existing `demographics`), property tax rate, commute, flood/terrain profile, typical lot sizes and zoning. |
| `journey_status`, `journey_advance` | Where you are in the process, what's next, and the checklist. |

### Builders (supporting the build track)
New tables:
- `builders`:
  - Name, type (production / semi-custom / custom) and areas or communities served.
  - Whether they build on your lot, price per square foot, and website and contacts.
  - Utah DOPL license number and status, plus a review summary with source links.
  - Tags and notes.
- `builder_interactions`: date, channel, summary, and the pasted or forwarded email text.
- `builder_bids`: the normalized line items (base price, allowances, inclusions, exclusions, timeline, warranty, draw schedule), with a raw attachment or text.
- `household_builders`: shortlist status (researching → contacted → bid requested → bid received → selected / passed).

Discovery (`builder_scout`) draws on:
- `web_search` and the Google Places API (optional key) for ratings and review snippets.
- BBB and Houzz pages via web search, and Parade of Homes participants.
- **Who is developing an area:** new subdivision plats and planning-commission agendas found by web search plus county sources, and active-community pages from production builders.
- DOPL license verification.

Tools:
- `builder_find`, `builder_save`, `builder_list`, `builder_log_interaction`.
- `builder_draft_message`: intro, question list or bid request, tailored to the profile and the lot. **Drafts only. You send it yourself.**
- `bid_compare`: a side-by-side table that flags missing items and allowances that look too low.

Replies get back in by pasting them into chat or forwarding them to the inbound address. The agent logs them against the builder.

The build-track playbook covers each stage end to end: lot due diligence, construction-loan pre-qual, builder selection, design and plans, permits, the draw schedule and inspections, CO, and conversion to a permanent loan. For each stage it says what to do, who to hire, which questions to ask, and what to watch for. **Architecture, engineering and design tooling is deferred.** For now the agent only guides you through hiring those people and the decisions they'll ask you to make.

### Background worker: "notify me when something comes on the market"
- `python -m app.worker` runs as a second Railway service on a cron schedule (e.g. every 6h). It's the same Docker image.
- For each active saved search it:
  1. Queries providers and dedups against `listings`.
  2. **Hard-filters** in Python (price, beds, acreage, area).
  3. Has the subtask model **soft-score** survivors against the intent and profile. It runs the cheap land checks (flood, zoning) only on survivors.
  4. Writes `matches` and `inbox_items`.
- The inbound email webhook feeds the same pipeline, so portal alerts get scored exactly like API results.
- **Email digest** via Resend: instant for high-score matches, daily summary for the rest. Every email links back into the app.

### The process guide (buying and building)
`app/journey/playbooks.yaml` defines stages with entry criteria, checklists, and "things people miss."
- **Buy track:** goals → budget → pre-approval → search → tour → offer → inspection/appraisal → close.
- **Build track:** goals → budget → construction-loan pre-qual → land search → due diligence (zoning, well/septic perc, utilities, access/easements, CC&Rs) → builder selection → plans/permits → construction draws → CO → convert to permanent.

The agent reads the current stage into its prompt and nudges proactively ("you haven't gotten pre-approved
yet; here's why it matters before touring"). This is data, not code, so it's easy to extend.

### UI (`web/`, still vanilla JS, no build step)
- Left: chat, with persisted conversations.
- Right tabs: **Map**, plus:
  - **Profile**: what it knows, editable.
  - **Searches**: saved searches.
  - **Inbox**: matches with score, reasons, and dismiss/save actions.
  - **Journey**: stage and checklist.
  - **Budget**: the affordability table.
- Login page with magic link.

### Housekeeping
- Update model defaults in `app/config.py`: `agent_model` → `claude-sonnet-5-5`, `subtask_model` → `claude-haiku-5-5`. Check the tool-loop params in `agent.py` against current SDK docs (claude-api skill) during implementation.
- `app/mcp.py`: expose the new tools too, so Claude Desktop gets the same memory.
- Add a `tests/` suite. Today there are none.

---

## Phases (each one is deployable and useful on its own)
1. **Foundation + memory.**
   - Schema, magic-link auth, persisted conversations.
   - Profile, notes and audit log, plus profile tools and the profile panel.
   - Model update, first Railway deploy with Postgres (pgvector).
   - *Result: an agent that remembers you.*
2. **Money.** `app/finance` engine + `affordability`, `mortgage_rates`, `loan_programs`, Budget panel.
3. **Listings + alerts.**
   - `ListingProvider` with RentCast and email ingestion, `listing_search`, saved searches.
   - Worker cron, scoring, inbox, Resend digest.
4. **Place intelligence.** `commute`, `compare_areas`, `evaluate_property` scorecard wiring in the existing land tools.
5. **Journey.** Buy and build playbooks, stage packs, journey tools, proactive nudges, Journey panel.
6. **Builders.** The `builder_scout` specialist, builder tables, outreach drafts, interaction log, bid comparison, and a Builders panel.
7. **Later / optional.**
   - MLS VOW provider, if you get licensed or partner with an agent.
   - Plaid import, SMS/push, multi-household signup.
   - The agent sending email from its own inbox (with your approval).
   - Design and architecture planning tools.

## Verification
- **Unit tests** (`pytest`):
  - Finance math against known amortization/PITI examples.
  - Profile patch validation.
  - Listing normalization and dedup.
  - Email-alert parser against saved sample emails (Zillow/Redfin fixtures).
  - Hard-filter logic.
- **Agent eval script** (`scripts/eval_agent.py`): scripted multi-turn conversations. For example, "I make $X, have $Y saved, want 5 acres near Heber with pigs." It asserts that the profile gets populated, a saved search is created, and the affordability numbers are within tolerance.
- **Local end-to-end:** run uvicorn with a Postgres container, then:
  - Log in, chat, and confirm the profile panel fills in.
  - Run `python -m app.worker --once` and see inbox items appear.
  - Send a test email to the webhook.
  - Use Playwright screenshots of each panel.
- **Deploy:** Railway web + worker services, `/health` reports DB, providers and Resend config. Then a live smoke test of one chat and one worker run.
