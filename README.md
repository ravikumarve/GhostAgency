# Ghost Agency

**AI employee platform** — deploy specialised AI agents for businesses at $500–$2,500/mo per seat. Built for solo operators and agencies.

[Business plan](GHOST_AGENCY.md) · [Developer guide](DEVELOPING.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Demo](#quick-start)

---

## Overview

<p align="center">
  <img src="screenshots/dashboard.png" alt="Ghost Agency — Dashboard" width="800">
</p>

Ghost Agency is an **AI Workforce-as-a-Service** platform: a Glass Brutalism
dashboard, five pluggable LLM providers, and 12 specialised agents across 10
departments. Each agent is a virtual employee — it answers support tickets,
qualifies leads, drafts content, reviews contracts — and each one writes its own
structured audit log per client.

Runs on a laptop. No GPU, no Docker, no queue, no database server.

---

## Quick start

**Requirements:** Python 3.10+ (3.12 is what it is tested on). Nothing else —
SQLite ships with Python.

```bash
unzip GhostAgency-v1.0.0.zip && cd GhostAgency-v1.0.0

python3 init.py --install --seed   # .env + secrets + venv + deps + registry check
python3 doctor.py                  # pre-flight: what is missing and what to run
```

`init.py` asks for a provider key. **You can skip it** — it sets
`GHOST_MOCK_AI=true` so the whole pipeline runs with canned answers until you
add one:

```bash
# see the agents work, no API key, no network
PYTHONPATH=. GHOST_MOCK_AI=true .venv/bin/python ghostagency/demo/run_demo.py

# then the dashboard
PYTHONPATH=. .venv/bin/python -m uvicorn ghostagency.api.main:app --port 8000
# open http://localhost:8000
```

Add a real key later in `.env` and flip `GHOST_MOCK_AI=false`:

```env
LLM_PROVIDER=gemini          # openai | anthropic | gemini | nim | ollama
GEMINI_API_KEY=...
```

Every agent, its squad, price tier and registration status:

```bash
PYTHONPATH=. .venv/bin/python ghostagency/scripts/list_agents.py
```

---

## Dashboard Screenshots

<table>
  <tr>
    <td align="center"><b>Dashboard</b></td>
    <td align="center"><b>Agents</b></td>
  </tr>
  <tr>
    <td><img src="screenshots/dashboard.png" alt="Dashboard" width="400"></td>
    <td><img src="screenshots/agents.png" alt="Agents" width="400"></td>
  </tr>
  <tr>
    <td align="center"><b>Clients</b></td>
    <td align="center"><b>Stats</b></td>
  </tr>
  <tr>
    <td><img src="screenshots/clients.png" alt="Clients" width="400"></td>
    <td><img src="screenshots/stats.png" alt="Stats" width="400"></td>
  </tr>
</table>

<details>
<summary><b>Settings & API Documentation</b></summary>

<br>
<b>Settings Page</b><br>
<img src="screenshots/settings.png" alt="Settings" width="800">
<br><br>
<b>API Documentation (Swagger)</b><br>
<img src="screenshots/api-docs.png" alt="API Docs" width="800">
</details>

> **Agents** and **Squads** read the live registry. **Clients** and **Stats**
> render a representative data set so the UI is explorable before you wire
> billing — your real per-client history is in `logs/<client>/...`. See
> [Known limits](#known-limits).

---

## AI Workforce

| Department | Agents | Price/mo | Capability |
|---|---|---|---|
| Support | 3 | $600–900 | Tickets, billing, technical help |
| Sales | 1 | $900–1,500 | Lead qualification, outreach |
| Content | 1 | $500–800 | Social media, blog, SEO |
| Operations | 1 | $1,200–2,000 | EA, scheduling, projects |
| Data | 1 | $1,000 | Research, analytics, reporting |
| Dev | 1 | $1,500 | Code review, QA, technical support |
| Finance | 1 | $800 | Invoicing, expense tracking |
| HR | 1 | $900 | Recruitment, onboarding |
| Legal | 1 | $2,000 | Contract review, compliance |
| Custom | 1 | Custom | Client-specific agents |

**12 agents across 10 squads**, built to scale to 156+ roles — adding one is a
class, a registry line and a test ([DEVELOPING.md](DEVELOPING.md)).

---

## Architecture

```
Client → Agent Registry → AI Agent → Knowledge Base → LLM → Response
```

| Layer | Technology |
|---|---|
| LLM | OpenAI (default) · Anthropic · Gemini · NVIDIA NIM · Ollama |
| API | FastAPI · REST · async · `?`-free JSON bodies |
| Auth | Bearer license key, verified against Gumroad when you set credentials |
| Rate limiting | In-memory, per key or per IP, 60 rpm default |
| Settings | SQLite key-value store, runtime overrides that beat `.env` |
| UI | Glass Brutalism · Jinja2 · CSS animations |
| Logging | Structured JSON per client / squad / agent |
| Packaging | `init.py` wizard · `doctor.py` pre-flight · `.env.example` |

### One client or twenty

`client_name` on every call selects the log directory, so a single deployment can
serve several businesses with separate audit trails and separate knowledge bases.
Rate limiting keys on the license token, so one client cannot starve another.

Agent logs land in `logs/<client_name>/<squad>/<agent>/` — one JSON line per
interaction, with model, provider, duration and any error. Full layout and how to
read them: [DEVELOPING.md](DEVELOPING.md#where-the-agent-logs-go).

### Config

Provider selection order is **settings DB → `LLM_PROVIDER` → `openai`**, with an
automatic fallback chain on connection failure. Switching to Anthropic:

```env
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
```

If a change in `.env` appears to be ignored, a row saved in the `/settings` page
is winning — see [TROUBLESHOOTING](TROUBLESHOOTING.md). All options are in
[.env.example](.env.example).

---

## Production & Deploy

### Render (One-Click Blueprint)

The repo includes [render.yaml](render.yaml) and [Dockerfile](Dockerfile) for Render free-tier deployment:

1. Connect the repository in Render (**New → Blueprint**), or run `docker build -t ghostagency . && docker run -p 8000:8000 --env-file .env ghostagency`.
2. Set `GEMINI_API_KEY` (or `OPENAI_API_KEY` / `ANTHROPIC_API_KEY`), flip `GHOST_MOCK_AI=false` when ready for live calls, and set `GUMROAD_PRODUCT_ID` + `GUMROAD_ACCESS_TOKEN` to enable license verification.
3. Health probe: `GET /api/v1/health`.

### Cloudflare Workers (Edge Landing + Proxy)

Build static landing assets and deploy the edge worker ([wrangler.jsonc](wrangler.jsonc)):

```bash
.venv/bin/python scripts/build_cf.py
npx wrangler deploy
```

### Self-Hosted Uvicorn

```bash
PYTHONPATH=. .venv/bin/python -m uvicorn ghostagency.api.main:app \
  --host 0.0.0.0 --port 8000 --workers 2
```

Behind nginx/Caddy, terminate TLS there and keep the app on loopback. Set
`RATE_LIMIT_REQUESTS_PER_MINUTE`, point `GHOST_LOG_DIR` at a persisted volume,
and set `GUMROAD_PRODUCT_ID` + `GUMROAD_ACCESS_TOKEN` to switch the license gate
from "open" to real verification.

---

## Testing

```bash
PYTHONPATH=. .venv/bin/python -m pytest -q                    # 167 tests
PYTHONPATH=. .venv/bin/python -m pytest tests/api -q          # HTTP layer, hermetic
PYTHONPATH=. .venv/bin/python -m pytest --cov=ghostagency -q  # with coverage
```

The HTTP suite fakes the provider, so it passes with no key and no local model.

---

## Adding agents

A class in the right squad directory, one registry line, one test. Full contract
and a working example: [DEVELOPING.md](DEVELOPING.md#add-an-agent).

```bash
PYTHONPATH=. .venv/bin/python ghostagency/scripts/validate_registry.py   # [OK] Registry valid
```

---

## Ask the copilot

The repo ships with a read-only copilot that answers from these files only — it
indexes the docs, `.env`, routes, registry and config, then quotes the passage
with a `file:line` citation. No API key, no network, no invented commands.

```bash
python3 copilot/copilot.py "how do i add an agent"
python3 copilot/copilot.py "it says ollama error 404"
python3 copilot/copilot.py "how do i change the provider"
python3 copilot/copilot.py --rebuild     # after you edit the docs
python3 copilot/copilot.py --eval        # 30-question check
```

If the index has nothing, it says so and points at `doctor.py` instead of guessing.

---

## install.sh

`bash install.sh` is a thin convenience wrapper around the same venv + pip steps
`init.py --install` performs, kept for anyone who prefers one command and no
wizard. `init.py` is the supported path because it also writes `.env`, generates
the auth secret, seeds the registry check and prints the commands for your machine.

---

## Known limits

Honest list, so nothing surprises you after purchase:

- **Clients / Stats dashboard pages are sample data.** Agents and Squads are live
  from the registry; per-client billing does not exist yet. Your real usage is in
  `logs/`.
- **Rate limiting is in-process.** Two uvicorn workers means two independent
  counters. Use one worker, or front it with nginx `limit_req` if you need a
  global limit.
- **No conversation memory between calls.** `conversation_history` exists on the
  agent, but each HTTP request constructs a fresh agent instance. Multi-turn chat
  needs a session store you supply.
- **License verification only bites when configured.** With no Gumroad
  credentials the gate is open, which is deliberate for a self-hosted single-tenant
  install. `license_mode()` tells you which state you are in.

---

## Status

- **12 agents** across **10 squads** (every department filled)
- **5 LLM providers** with automatic fallback
- **Settings page** with SQLite persistence
- **Glass Brutalism UI** — landing page, dashboard, API docs
- **167 tests**, hermetic HTTP layer, `doctor.py` pre-flight, `init.py` one-command install
- Ready for single-tenant deployment

---

*Ghost Agency — Turn AI into your invisible workforce.*
