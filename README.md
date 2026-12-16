# Multi-Agent Repair Dispatch

**A LangGraph multi-agent system that takes real reports of urban infrastructure faults from intake to repair-crew dispatch.**

Potholes, dark traffic signals, open manholes, running hydrants and fallen trees arrive as a stream of
public service requests. Five worker agents share state to validate them, merge duplicates, gather evidence,
rank urgency and assign crews. A critic agent sends weak plans back for revision, and a human supervisor
approves urgent dispatches. Everything is visible on a 3D map as it happens.

**[Try it yourself](https://ak4shr.github.io/UrbanRelay_App/)**: report a fault anywhere in New York, watch the
agents classify, investigate and prioritise it, approve the dispatch as the supervisor, and follow your request
until a crew repairs it. Or [watch a recorded run](https://ak4shr.github.io/UrbanRelay_App/#watch) over real requests.

[![CI](https://github.com/Ak4shR/UrbanRelay_App/actions/workflows/ci.yml/badge.svg)](https://github.com/Ak4shR/UrbanRelay_App/actions/workflows/ci.yml)
[![Demo site](https://github.com/Ak4shR/UrbanRelay_App/actions/workflows/pages.yml/badge.svg)](https://github.com/Ak4shR/UrbanRelay_App/actions/workflows/pages.yml)
[![Open in Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/Ak4shR/UrbanRelay_App)

---

## How it works

```mermaid
flowchart LR
    feed[(Real service<br/>requests)] --> intake
    intake[Intake agent<br/>validate, classify,<br/>flag hazards] --> clustering
    clustering[Clustering agent<br/>geospatial merge<br/>of duplicates] --> context
    context[Context agent<br/>ReAct over MCP tools] --> prioritizer
    prioritizer[Prioritiser agent<br/>urgency 0-100, P1-P4] --> dispatcher
    dispatcher[Dispatcher agent<br/>Hungarian assignment,<br/>Pydantic work orders] --> critic
    critic{Critic agent} -- revise priority --> prioritizer
    critic -- re-plan crews --> dispatcher
    critic -- approved --> human[Human-in-the-loop<br/>interrupt / resume]
    human --> commit[(Work orders +<br/>vector memory)]
    mcp[[MCP server<br/>weather, schools and hospitals,<br/>location history, similar cases,<br/>crew availability]] -.-> context
```

| Agent | What it does | How |
|---|---|---|
| **Intake** | Rejects unusable reports (no location, outside the service area, future timestamps, spam), classifies the fault and flags hazards | Rules plus an LLM batch call for free text. The model can't revive a report that failed hard validation, and its hazard flags are restricted to a fixed vocabulary |
| **Clustering** | Merges reports of the same fault, including reports that join an incident still open from an earlier batch | Complete-linkage agglomerative clustering on haversine distance (no chaining along a street), with matching addresses counted as the same place |
| **Context** | Gathers evidence: weather (freeze-thaw, rain), schools and hospitals nearby, earlier requests at the spot, similar past cases, open incidents nearby | The riskiest incidents get a **ReAct loop** in which the LLM chooses tools; the rest get a fixed tool plan. Either way every call goes through the **MCP** protocol |
| **Prioritiser** | Scores urgency 0 to 100 (P1 is crew within 4 h, P4 is scheduled) with an evidence-citing rationale | A transparent rule score is always computed; the LLM gives its own judgement with the rule score as a reference |
| **Dispatcher** | Assigns crews and writes **Pydantic work orders** with field instructions | Min-cost bipartite matching (Hungarian algorithm): travel time weighted by priority, skill constraints, capacity, and a "leave queued" option whose cost rises steeply with priority |
| **Critic** | Reviews the plan and sends it back (a **reflection loop**, up to 2 rounds) | Policy checks: safety floors, P1 response time, skill and department match, capacity. An LLM reviewer adds consistency issues |
| **Supervisor** | Approves P1 and low-confidence dispatches | LangGraph `interrupt()` pauses the run; the API resumes it with `Command(resume=...)` |

**LLMs.** Gemini 3.8 Flash (`gemini-3.8-flash`) is the primary model, with Groq-hosted Qwen
(`qwen/qwen3.8-27b`) as the fallback. Both are called over their REST APIs behind a router with
JSON-schema validation, a repair retry and a circuit breaker. With no API key, every agent falls back to its
rule path, so the whole system (and CI) runs offline.

**Memory.** Every finished incident is stored in a vector memory (hashed character n-gram embeddings in
SQLite with cosine search). Older real requests seed it with their actual outcomes, so the agents learn from
precedent, for example "reports like this at this spot were usually not found on inspection".

## Guardrails

| Layer | What it does |
|---|---|
| **Input** | Validates location, length and time; rate-limits; screens for text that tries to instruct the agents |
| **Prompt injection** | A flagged report is still triaged by the rules, but its wording is never sent to a model |
| **Output** | Every model reply must match a Pydantic schema, with one repair attempt; unknown hazard flags are dropped |
| **Unfamiliar reports** | Wording the rules do not know goes to the model if there is one. If it still fits no category, a person decides before a crew goes |
| **Authority** | Code, not the model, enforces safety floors, crew skills and capacity. The model cannot lower a critic's floor |
| **Failure** | Gemini, then Groq, then rules. A circuit breaker skips a provider that keeps failing |
| **Human** | P1, low-confidence and overtime dispatches wait for a supervisor, protected by `SUPERVISOR_TOKEN` |

The injection screen is pattern-based, so it will miss some attacks. That is why the authority layer exists.

**Observability.** LangSmith traces every LangGraph run, agent and raw provider call when
`LANGSMITH_TRACING=true`.

## Try it yourself (no server needed)

The demo site runs the same pipeline in your browser. `frontend/src/engine` is a TypeScript port of the
agents' deterministic rules. It emits the same events as the Python service, so every panel works the same
way against the browser engine, a recorded run or the live API.

- **Report a fault:** drop a pin or search an address, describe the problem, and see the intake agent's reading
  (category and hazards) update as you type. Six ready-made scenarios each show off one behaviour: the critic
  raising an open manhole next to a school to P1, three neighbours' pothole reports merging into one job, a
  report that is not a fault being turned away, and so on.
- **My requests:** every report becomes a ticket that moves through received → checked → prioritised →
  supervisor → crew on the way → on site → repaired.
- **You are the supervisor:** P1 and P2 dispatches wait for you to approve, reject or raise them to P1. You can
  also switch on auto-approve.
- **Real context:** weather (Open-Meteo) and nearby schools and hospitals (OpenStreetMap) are looked up live
  from your browser. Location history and precedent come from real past requests.
- **City activity:** stream real requests in the background so crews are busy and queues form.

The browser engine uses the rules only (no LLM). Run the API (below) for the Gemini/Qwen agents; the same UI
then talks to it. `tests/fixtures/parity.json` is checked by both `pytest` and `vitest`, so the two
implementations cannot drift apart.

## Real data, real ground truth

Reports come from a public Open311-style service-request feed via the Socrata API. The default is the
[NYC Open Data 311 dataset](https://data.cityofnewyork.us/Social-Services/311-Service-Requests-from-2010-to-Present/erm2-nwe9),
filtered to infrastructure faults. A weekly GitHub Action refreshes the bundled snapshot (requests from
about three weeks ago, so most are already closed).

Each request's closure record (responding agency, resolution text, time to close) is the **ground truth**.
It is kept apart from the report and never shown to the agents. Crew rosters and depots are simulated.

## Evaluation

`urbanrelay-eval` replays held-out real requests through the multi-agent system and through an
**LLM-only baseline** (one model call per batch with no clustering, tools, memory, critic or optimiser).
It then scores both against the repair records:

- **Duplicate detection** precision, recall and F1 against requests the city closed as duplicates
- **Dispatch precision**: share of crew dispatches that led to a real repair
- **Wasted dispatch rate**: dispatches for duplicates or faults that were not found
- **Actionability AUC**: does the urgency score separate repaired faults from no-fault reports?
- **Urgency Spearman**: urgency against how fast the city actually fixed it (a proxy)
- **Routing accuracy** against the responding agency
- **LLM-as-judge** (1 to 5 on evidence, priority fit and actionability) when an API key is set

Both systems see the same reports, and each gap gets a bootstrap 95% interval, so a difference is only claimed
when it is larger than chance. From the run of 16 December 2026 on all 672 held-out requests:

| | Multi-agent system | Simple rules, no agents | Reading |
|---|---|---|---|
| Crews sent | 309 | 672 | |
| Dispatches that led to a repair | **56%** | 43% | Better (gap 8 to 17 points) |
| Real faults that got a crew in the window | 82% | 100% | The cost of having a limited number of crews |
| Urgency score separates real faults (AUC) | 0.60 | 0.65 | No clear difference |

**Limits.** This run used the agents' rules, not a language model, so it says nothing yet about what the LLM adds.
It covers one day in one city, crews are simulated, and approvals are granted automatically. Set the repository
variable `EVAL_USE_LLM=true` with an API key to compare against a single LLM call and run the judge.

The latest results are in [`reports/eval_report.md`](reports/eval_report.md) and the demo's Evaluation
tab. The Streamlit dashboard (`streamlit run dashboard/app.py`) shows them alongside live work orders.

## Run it

### In the browser (nothing installed locally)
Click **Open in Codespaces** above. The dev container installs everything. Then run:

```bash
make api        # FastAPI on :8000, replaying real requests through the agents
make web        # 3D dashboard on :5173 (proxies /api to :8000)
make dashboard  # Streamlit evaluation dashboard on :8501
```

### With Docker
```bash
docker run -p 8000:8000 -e GEMINI_API_KEY=... ghcr.io/ak4shr/urbanrelay_app:latest
# open http://localhost:8000
```

### Locally
```bash
pip install -e ".[dev,dashboard]"
cd frontend && npm install && cd ..
cp .env.example .env   # all keys optional
make api & make web
```

### Deploy
- **Render**: New → Blueprint → this repo (uses `render.yaml` and the Dockerfile; free plan).
- **Any container host**: the image on GHCR serves the API and the built dashboard on `$PORT`.
- **Static demo**: GitHub Pages, rebuilt by the *Demo site* workflow on every push.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `GEMINI_API_KEY` / `GEMINI_MODEL` | none / `gemini-3.8-flash` | Primary model |
| `GROQ_API_KEY` / `GROQ_MODEL` | none / `qwen/qwen3.8-27b` | Fallback model |
| `FEED_MODE` | `replay` | `replay` (bundled real snapshot, loops), `live` (polls the public API), `off` |
| `FEED_INTERVAL_S` / `BATCH_SIZE` | `20` / `12` | Batch cadence |
| `APPROVAL_MIN_LEVEL` | `P1` | Levels at or above this need a supervisor |
| `AUTO_APPROVE_AFTER_S` | `0` | Auto-approve after N seconds (0 waits for a person) |
| `MAX_CRITIC_ROUNDS` / `REACT_MAX_INCIDENTS` | `2` / `4` | Reflection depth and how many incidents get a ReAct loop per batch |
| `ENABLE_NETWORK_TOOLS` | `true` | Weather and OpenStreetMap lookups |
| `LANGSMITH_TRACING` / `LANGSMITH_API_KEY` | `false` | Tracing |
| `SUPERVISOR_TOKEN` | none | Access code for approvals. **Set this on any public deployment** |
| `INBOUND_WEBHOOK_SECRET` | none | Turns on the signed report webhook |
| `OUTBOUND_WEBHOOK_URL` / `OUTBOUND_WEBHOOK_SECRET` | none | Where to send approval and dispatch events |

## API

| Method | Path | |
|---|---|---|
| GET | `/api/health`, `/api/status`, `/api/state` | Health, engine status, full snapshot |
| GET | `/api/stream` | Server-Sent Events: every agent decision as it happens |
| POST | `/api/reports` | Submit a citizen report (validated, rate-limited, safe to retry with an `Idempotency-Key`) |
| POST | `/api/webhooks/reports` | Another system pushes a report (signed) |
| GET | `/api/approvals` | Work orders waiting for a supervisor |
| POST | `/api/runs/{run_id}/decisions` | Approve, reject or override, which resumes the paused graph (needs the supervisor token if set) |
| GET | `/api/work-orders`, `/api/crews`, `/api/eval` | Orders, crews, latest evaluation |

### Webhooks

**In:** `POST /api/webhooks/reports` takes `{external_id, text, lat, lon, address}`. Send `X-Timestamp` (Unix seconds) and
`X-Signature-256: sha256=HMAC(secret, timestamp + "." + body)`. Requests older than five minutes are refused, and a
repeated `external_id` returns the first answer instead of filing the fault twice.

**Out:** set `OUTBOUND_WEBHOOK_URL` (an n8n webhook, for example) to receive `approval_required` and
`work_orders_committed` events. They are signed the same way, retried up to three times, and carry an `X-Webhook-Id`
so the receiver can ignore repeats.

The MCP tool server also runs standalone over stdio: `urbanrelay-mcp`.

## Tests

`pytest` covers prompt injection, supervisor access, safe retries and signed webhooks, along with data normalisation, every agent (including LLM, ReAct and failure paths), the provider
adapters, the router's fallback and circuit breaker, the MCP tools, the full LangGraph run with critic
revisions and interrupt/resume, the API (validation, rate limiting, approvals), the evaluation harness and
the dashboard. `npm test` covers the browser engine (full runs, critic loop, approvals, queueing, tool failures), its
tools, the ticket tracker, the state reducer and rule parity with Python. Playwright drives the built site in
Chromium: it files reports, approves the dispatch and waits for the repair. CI also builds the Docker image
and smoke-tests it.

## Project layout

```
urbanrelay/          agents/, llm/, tools/, eval/, graph.py, engine.py, api.py, mcp_server.py
frontend/            React + deck.gl + MapLibre 3D dashboard (live and replay modes)
dashboard/           Streamlit evaluation dashboard
scripts/             snapshot fetcher, demo recorder
tests/               pytest suite
.github/workflows/   CI, weekly data refresh, Pages demo, container publishing
```

MIT licensed.
