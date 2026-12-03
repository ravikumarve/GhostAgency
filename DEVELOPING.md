# Developing Ghost Agency

Everything a buyer needs to change the product: add an agent, add a squad, swap
the LLM provider, or call the API. If you only want to *run* it, read
[README.md](README.md) first.

---

## Layout

```
ghostagency/
  core/
    base_agent.py        AIAgent — every agent inherits this
    agent_registry.py    AGENT_REGISTRY slug → class, plus TOTAL_AGENTS
    config.py            env loading, DEFAULT_MODEL, API_PREFIX, paths
    logger.py            per-client/per-agent structured JSON logs
    settings_db.py       SQLite key-value overrides (written by /settings)
    exceptions.py        LLMConnectionError, KnowledgeBaseError, ...
  agents/
    squad_support/  squad_sales/  squad_content/  squad_ops/  squad_data/
    squad_dev/      squad_finance/ squad_hr/    squad_legal/ squad_custom/
  kb/loader.py           reads a text/markdown file into the agent prompt
  integrations/
    llm_client.py        get_llm_client() — provider factory + fallback chain
    providers/           openai.py, anthropic.py, gemini.py
    nim_client.py        NVIDIA NIM provider
    ollama_fallback.py   local Ollama provider
    gumroad.py           license verification
  api/
    main.py              create_app()
    routes/              agents.py, squads.py, health.py, dashboard.py
    middleware/          auth.py (license gate), rate_limiter.py
  demo/                  run_demo.py, run_squad_demo.py
  scripts/               list_agents.py, validate_registry.py
tests/                   167 tests; tests/api/ carries the HTTP layer
static/                  dashboard CSS/JS
```

Two rules that keep the tree honest:

- **Nothing imports `AIAgent` twice.** New agents subclass it, never re-implement it.
- **`agent_registry.py` is the only place a slug maps to a class.** If an agent is
  not registered, it does not exist to the API, the dashboard, or the tests.

---

## Add an agent

1. Create the module in the right squad directory:

```python
# ghostagency/agents/squad_support/support_refunds.py
from __future__ import annotations

from typing import Optional

from ghostagency.core.base_agent import AIAgent


class SupportRefundsAgent(AIAgent):
    agent_slug = "support-refunds"
    squad = "support"
    display_name = "Support Refunds Agent"
    price_tier = "$900/month"

    def primary_action(self, message: str, **kwargs) -> str:
        prompt = f"Handle this refund request politely.\n\n{message}\n\nResponse:"
        try:
            response = self._call_llm(prompt)
            self._log_interaction("handle_refund", message, response)
            return response
        except Exception as exc:  # never leak a stack trace to a customer
            self.logger.error("refund_failed", error=str(exc))
            return "I apologize — I could not process that just now. A human will follow up."

    def get_role_prompt(self) -> str:
        return "You are a calm, policy-aware refunds specialist."
```

2. Register it in `ghostagency/core/agent_registry.py` — both the import and the
   `AGENT_REGISTRY` entry:

```python
from ghostagency.agents.squad_support.support_refunds import SupportRefundsAgent
...
    "support-refunds": SupportRefundsAgent,
```

3. Prove it:

```bash
PYTHONPATH=. .venv/bin/python ghostagency/scripts/validate_registry.py   # [OK] Registry valid
PYTHONPATH=. .venv/bin/python ghostagency/scripts/list_agents.py          # shows the new row
PYTHONPATH=. .venv/bin/python ghostagency/demo/run_squad_demo.py --squad support
```

Register an agent and the API exposes it immediately: `GET /api/v1/agents`,
`POST /api/v1/agents/support-refunds/execute`,
`POST /api/v1/squads/support/execute`.

### What the base class already does for you

| You get | From |
|---|---|
| `.client_name`, `.model` | `AIAgent.__init__` |
| `.knowledge_base` loaded from a path | `AIAgent._load_kb` (`KnowledgeBaseError` if the file is missing) |
| `.logger` writing `logs/<client>/<squad>/<agent>/` | `ghostagency.core.logger.get_logger` |
| `_call_llm(prompt)` with the configured provider and fallback chain | `_ChainedProvider` |
| `_log_interaction`, `_needs_escalation`, `_escalate_ticket` | `AIAgent` helpers |

Do not override `_call_llm`. If a provider misbehaves, fix the provider.

---

## Where the agent logs go

Every agent run writes one JSON line per interaction. The agent logs are kept
per client, per squad, per agent:

```
logs/<client_name>/<squad>/<agent_slug>/YYYY-MM-DD.json
```

```
logs/acme-corp/support/support-refunds/2026-11-19.json
```

Each line carries `event`, `message`, `response`, `duration_ms`, `model`,
`provider` and a timestamp. Anything you log inside a subclass with
`self.logger.error("refund_failed", error=str(exc))` lands in the same file, with
`error` as a field — that is why the calls take kwargs instead of a formatted
string.

Reading them:

```bash
ls -t logs/acme-corp/support/support-refunds/ | head -1     # newest file
tail -n 1 logs/acme-corp/support/support-refunds/*.json     # last interaction
```

Two things worth knowing:

- **`client_name` decides the directory.** There is no global log; the same agent
  serving two clients keeps two separate audit trails.
- **`GHOST_LOG_DIR` moves the root.** Logs default to `./logs`; point the env var
  at a persisted volume in production, otherwise a container restart loses the
  history.

The `/dashboard` Clients and Stats pages do not read these files — they render a
representative data set. `logs/` is the real record.

---

## Add a squad

A squad is a directory plus a `squad` string. Nothing else:

1. `ghostagency/agents/squad_partnerships/__init__.py`
2. Your agent module in it, with `squad = "partnerships"`
3. Register the class. `GET /api/v1/squads` derives squad membership from
   `AGENT_REGISTRY`, so a one-agent squad appears with `agent_count: 1`.
4. `POST /api/v1/squads/partnerships/execute` works once one agent is registered.
   Role matching is fuzzy on purpose — `tier1`, `Tier 1` and `support-tier1` all
   hit the same agent.

---

## Swap the LLM provider

Selection order is **settings DB → `LLM_PROVIDER` → `openai`**:

```bash
# .env
LLM_PROVIDER=gemini
GEMINI_API_KEY=...
```

| Provider | `LLM_PROVIDER` | Key |
|---|---|---|
| OpenAI (or any compatible endpoint via `OPENAI_BASE_URL`) | `openai` | `OPENAI_API_KEY` |
| Anthropic | `anthropic` | `ANTHROPIC_API_KEY` |
| Google Gemini | `gemini` | `GEMINI_API_KEY` |
| NVIDIA NIM | `nim` | `NIM_API_KEY` |
| Ollama (local CPU) | `ollama` | none — needs `ollama serve` |

Fallback is automatic: `openai → anthropic → gemini → nim → ollama`, and
`nim → ollama`. Only connection/auth failures fall through; a successful HTTP
call that returns prose never triggers a second provider.

A value saved on `/settings` beats `LLM_PROVIDER`. If you edit `.env` and nothing
changes, clear it on the Settings page — that is the single most common cause of
"my new key is ignored".

---

## Call the API

`API_PREFIX` defaults to `/api/v1`.

```bash
# list agents / squads
curl -H "Authorization: Bearer $KEY" localhost:8000/api/v1/agents
curl -H "Authorization: Bearer $KEY" localhost:8000/api/v1/squads

# execute one agent — JSON body, not query parameters
curl -X POST localhost:8000/api/v1/agents/support-tier1/execute \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"input": "Where is my order?", "client_name": "Acme"}'

# execute by role inside a squad
curl -X POST localhost:8000/api/v1/squads/support/execute \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"agent_role": "tier1", "input": "Refund please", "client_name": "Acme"}'
```

Interactive docs at `/api/v1/docs`. `client_name` becomes the log directory, so
one deployment can serve several clients with separate audit trails.

### Auth and licensing

`license_mode()` reports what the gate is doing:

| Mode | When | Behaviour |
|---|---|---|
| `mock` | `GHOST_MOCK_AUTH=true` | every key passes |
| `open` | no Gumroad credentials | single-tenant install, every key passes |
| `gumroad` | `GUMROAD_PRODUCT_ID` + `GUMROAD_ACCESS_TOKEN` set | every key verified against Gumroad, refunds/chargebacks rejected |

Errors: `401` invalid or missing key, `422` malformed body, `429` over the
per-key rate limit, `400` knowledge-base path missing, `500` agent crashed.

---

## Tests

```bash
PYTHONPATH=. .venv/bin/python -m pytest -q                  # 167 tests
PYTHONPATH=. .venv/bin/python -m pytest tests/api -q         # HTTP layer only
PYTHONPATH=. .venv/bin/python -m pytest -k "escalat" -q      # by keyword
```

`tests/api/conftest.py` swaps `get_llm_client` for a fake, so the HTTP suite is
hermetic — it never needs a key or a local model. The squad tests patch the
provider client itself, because they assert on provider-specific failures. If
you add an agent, add its success **and** one failure test.
