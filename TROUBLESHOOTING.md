# Troubleshooting

Every entry below is a failure this repo actually produced, what causes it, and
the shortest command that fixes it. If your problem is not here, run
`python3 doctor.py` first — it checks the same list programmatically and prints a
redacted report you can attach to a support email.

```bash
python3 doctor.py            # human summary, exit 1 on FAIL
python3 doctor.py --json     # same checks, machine readable
python3 doctor.py --offline  # skip the health probe
```

---

## "I don't know where to start"

```bash
python3 init.py            # writes .env, picks a provider, generates secrets
python3 init.py --install  # + creates .venv and installs requirements.txt
python3 init.py --seed     # + validates the agent registry
python3 doctor.py          # verify
```

`init.py` never overwrites a value you already set. Re-run it as often as you like.
`python3 init.py --force` rotates the generated secrets.

---

## `ModuleNotFoundError: No module named 'ghostagency'`

The package is not installed; it is imported from the repo root. Either run
commands from the repo root with `PYTHONPATH=.`, or use the interpreter that
already has the project on its path:

```bash
PYTHONPATH=. .venv/bin/python ghostagency/scripts/list_agents.py
```

`init.py` writes the exact commands for your machine at the end of its run, and
`launch_layer.json` holds them under `commands`.

## `uvicorn: command not found` / `ERROR: Could not find a version that satisfies the requirement`

The virtualenv is not active or was never created. `init.py --install` does both
steps. To do it by hand:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
PYTHONPATH=. .venv/bin/python -m uvicorn ghostagency.api.main:app --port 8000
```

Use `.venv/bin/python -m uvicorn`, not bare `uvicorn` — that is why the command
works in one shell and not another.

## Python is older than 3.10

`init.py` and `doctor.py` print the version they found and the minimum. The code
uses `str | None` and `list[dict]` at runtime, so 3.9 will fail at import time
with a `TypeError` on `|`. Install 3.10 or newer, or point `python3` at one.

---

## The agent answers "I apologize — I could not process that just now"

That is the agent's catch block: the provider raised. The real error is in the
log, not the response:

```bash
ls logs/<client>/<squad>/<agent>/    # newest .json file
```

Common causes, in order:

1. **No provider key.** `doctor.py` reports `env.required` / `env.any_of`.
2. **`LLM_PROVIDER` points at a provider you have no key for.** The chain falls
   through to Ollama, which then fails too. Set `LLM_PROVIDER` to the one you
   actually configured.
3. **The model name does not exist** for that provider (a 404, not a 500).

## `Ollama error: Status 404`

Ollama is running but the model is not pulled:

```bash
ollama pull deepseek-r1:7b
curl http://localhost:11434/api/tags     # what is actually installed
```

`OLLAMA_URL` must be the full generate endpoint
(`http://localhost:11434/api/generate`), not the base URL. Remember Ollama is the
last link in every fallback chain, so this error often means *the provider you
wanted* failed first.

## I changed `.env` and nothing changed

The `/settings` page writes to `data/settings.db`, and **the settings DB beats
`.env`**. Open `/settings`, set the provider back to what you want (or clear the
row), and the env value takes effect again. This trips up almost everyone once.

## `401 Invalid or expired license key`

`license_mode()` in `ghostagency.integrations.gumroad` reports which gate is live:

- `open` — no `GUMROAD_PRODUCT_ID`/`GUMROAD_ACCESS_TOKEN`, every key passes.
- `mock` — `GHOST_MOCK_AUTH=true`, every key passes.
- `gumroad` — credentials set, so keys are verified. A key from another product,
  a refunded purchase, or a blank `Authorization: Bearer` header is rejected.

If you set the Gumroad credentials and locked yourself out, unset them or set
`GHOST_MOCK_AUTH=true` while you test.

## `422 Unprocessable Entity` on `/execute`

Both execute endpoints take a **JSON body**, not query parameters:

```bash
curl -X POST localhost:8000/api/v1/agents/support-tier1/execute \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"input": "Where is my order?"}'
```

`-d 'input=...'` (form encoding) and `?input=...` (query string) both produce 422.

## `429 Rate limit exceeded`

60 requests per minute, keyed on the bearer token (IP when there is no token).
`RATE_LIMIT_REQUESTS_PER_MINUTE` in `.env` changes it. `/api/v1/health`, `/static`
and the dashboard pages are never throttled. It is in-memory: restarting resets it.

## `400 Knowledge base not found`

`knowledge_base_path` was set but the file is not there. Paths are resolved from
the process working directory, so `knowledge_base_path: "kb.txt"` means "next to
where uvicorn was started". Use an absolute path if you are unsure.

## Port 8000 already in use

```bash
fuser -k 8000/tcp          # or: lsof -ti:8000 | xargs kill
PYTHONPATH=. .venv/bin/python -m uvicorn ghostagency.api.main:app --port 8010
```

`doctor.py` checks 8000 before you start and reports what is holding it.

## The dashboard shows the same four clients and $12,500

Correct, and by design in this build: the **Agents** and **Squads** pages read
the live registry, while **Clients** and **Stats** render a representative data
set so the UI is explorable before you wire billing. Your real per-client history
lives in `logs/<client>/...`. Treat Clients/Stats as a template to replace.

## Reset the settings database

`data/settings.db` holds the runtime overrides written by the `/settings` page —
provider, model, mock mode. It is safe to throw away; the app recreates it with
defaults on the next start. Two ways:

```bash
# keep a copy, then start clean
mv data/settings.db data/settings.db.bak

# or delete just one override and let .env win again
rm data/settings.db
```

If a value from `.env` seems ignored, the settings database is why: a saved row
beats the environment. Delete the row (or the file) and re-run `init.py`.

## The dashboard 500s on a fresh clone

Almost always a stale `data/settings.db` written by a different version:

```bash
mv data/settings.db data/settings.db.bak     # settings are recreated on next start
```

`data/` is gitignored and never ships in the zip.

## Tests fail with network or auth errors on my machine

Run the hermetic layer:

```bash
PYTHONPATH=. .venv/bin/python -m pytest tests/api -q
```

`tests/api/conftest.py` replaces the LLM client with a fake, so those tests pass
with no key and no local model. The squad tests patch the provider client
directly, because they assert on provider-specific failures.

## Nothing is generated in mock mode

`GHOST_MOCK_AI=true` short-circuits `_call_llm` before any network call and
returns a `[MOCK] ...` string. That is the point: it proves the API, routing,
registry, logging and dashboard work without spending tokens. Set it back to
`false` and add a key for real output.
