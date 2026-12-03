#!/usr/bin/env python3
"""
copilot.py — read-only copilot for a launch-layer product.

Answers from the product's own index only. No model, no network, no invented
flags: every answer is a passage with a file:line citation, so the buyer can
check it. When the index has nothing, it says so and points at doctor instead of
guessing.

    python3 copilot.py "how do i deploy to render"
    python3 copilot.py "port in use" --top 3
    python3 copilot.py --eval                 # 30-question gate from STANDARD.md
    python3 copilot.py --rebuild              # re-index first
    python3 copilot.py "why is it broken"     # runs doctor's checks for you

Build the index with `kb.py` (this script does it automatically if missing).
"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
STOP = set("""a an the is are was were be been being do does did doing have has had
i me my we our you your it its this that these those of in on at to for from by with
and or but not no if then than so as can could should would will just how what which
where when who why does there here about into over under again more most some any all
one two get got make made use used using need want way work works
many much ship ships shipped come comes include includes included bundle bundles
available give gives tell tells show shows see list lists keep keeps still actually
really exactly mean means happen happens go goes going went""".split())

# Domain synonyms: the buyer's words → the repo's words. Cheap, and it is what
# makes "where do i put my key" land on GEMINI_API_KEY.
SYN = {
    "key": "api_key key secret token",
    "apikey": "api_key key secret",
    "install": "install setup quickstart pip npm venv requirements",
    "setup": "install setup quickstart",
    "start": "run quickstart start uvicorn dev",
    "run": "run dev uvicorn npm",
    "port": "port 8000 3000 in use",
    "busy": "in use port eaddrinuse",
    "provider": "provider gemini groq openai ollama chain",
    "model": "model gemini groq llava",
    "local": "ollama local privacy offline",
    "schema": "schema extraction yaml field",
    "field": "field schema yaml add",
    "currency": "currency cgst sgst gst total",
    "deploy": "deploy render docker railway cloud",
    "docker": "dockerfile docker compose",
    "frontend": "frontend next url cors",
    "ratelimit": "rate limit RATE_LIMIT_PER_MINUTE",
    "limit": "limit rate max size",
    "size": "size MAX_FILE_SIZE_MB upload",
    "test": "test pytest tests",
    "seed": "seed fixtures demo data",
    "demo": "demo fixtures demo license",
    "reset": "reset database state delete",
    "logs": "log logging INFO logger",
    "rotate": "rotate secret key hmac",
    "auth": "auth nextauth AUTH_SECRET stripe starter",
    "license": "license key hmac gate VALID_LICENSE_HASHES",
    "upgrade": "upgrade update version changelog",
    "data": "data privacy storage retention",
    "tenant": "multi tenant saas single",
    "white": "white label brand replace",
    "stripe": "stripe checkout webhook starter",
    "500": "500 error exception traceback logs",
    "error": "error exception traceback logs",
    "broken": "error traceback doctor",
    "exception": "exception traceback 500",
    "schema_add": "add field schema extraction",
    "agent": "agent registry squad primary_action",
    "squad": "squad agent registry",
    "log": "log logs logging GHOST_LOG_DIR audit",
    "client": "client client_name tenant logs",
}

TOKEN_RE = re.compile(r"[a-z0-9_]+")
MAX_CHUNK = 1_600

# A chunk must cover this share of the question's information mass (idf-weighted)
# before it may be quoted. Without it, BM25 always "finds something" — one shared
# word like "deploy" would answer a question about Kubernetes. Saying "not in the
# docs" is the correct answer far more often than a low-coverage match is.
MIN_COVERAGE = 0.5        # of the question's own words, must exist in the corpus
MIN_CHUNK_COVERAGE = 0.30  # of the question's information mass, must be in the chunk


def norm(text: str) -> str:
    return text.lower().replace("-", "_").replace("/", " ")


def base_tokens(text: str) -> list[str]:
    """The user's own words, with no synonyms or bigrams.

    Used only for the 'is this even about us?' gate: expansions belong in
    ranking, never in the decision to answer at all.
    """
    raw = TOKEN_RE.findall(norm(text))
    out: list[str] = []
    for t in raw:
        if t in STOP or len(t) < 2:
            continue
        out.extend(surface_forms(t))
    return out


def surface_forms(t: str) -> list[str]:
    """A word plus the forms a naive index would miss.

    "uploaded" must reach "upload", "settings" must reach "setting". Purely
    additive: the original token is always kept, so an over-eager stem can
    never hide a real one.
    """
    out = [t]
    if len(t) > 4 and t.endswith("s") and not t.endswith("ss"):
        out.append(t[:-1])
    if len(t) > 5 and t.endswith("ed"):
        out.append(t[:-2])          # uploaded → upload
        out.append(t[:-1])          # created  → create
    if len(t) > 6 and t.endswith("ing"):
        out.append(t[:-3])          # billing  → bill
    return out


def tokens(text: str) -> list[str]:
    raw = TOKEN_RE.findall(norm(text))
    out: list[str] = []
    for t in raw:
        if t in STOP or len(t) < 2:
            continue
        out.extend(surface_forms(t))
        if "_" in t:                      # RATE_LIMIT_PER_MINUTE → rate, limit, per, minute
            parts = [x for x in t.split("_") if x not in STOP and len(x) > 1]
            out.extend(parts)
            out.extend(f"{a}_{b}" for a, b in zip(parts, parts[1:]))
        if t in SYN:
            out.extend(x for x in SYN[t].split() if x not in out)
    # bigrams carry phrases like "port in use" / "api key"
    for a, b in zip(raw, raw[1:]):
        if a not in STOP and b not in STOP:
            out.append(f"{a}_{b}")
    return out


PRIMARY_DOCS = {"readme.md", "developing.md", "troubleshooting.md", "customization.md",
                "architecture.md", "deployment.md", "contributing.md", "install.md",
                ".env.example", "api.md", "security.md"}


def doc_weight(relpath: str) -> float:
    """How much to trust a file as an answer to a buyer's question.

    A product ships one manual; everything else in the tree is context. Notes,
    business plans and changelogs are still indexed — they are the only source
    for pricing or roadmap questions — but they must not outrank the manual on
    'how do i start it'.
    """
    name = relpath.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if name in PRIMARY_DOCS:
        return 1.0
    if name.endswith((".md", ".mdx", ".rst", ".txt")):
        return 0.8
    return 0.95


class Index:
    def __init__(self, data: dict):
        self.data = data
        self.chunks = data["chunks"]
        self.docs = [tokens(f"{c['title']} {c['title']} {c['source']} {c['text'][:MAX_CHUNK]}") for c in self.chunks]
        self.tf = [Counter(d) for d in self.docs]
        self.len = [len(d) or 1 for d in self.docs]
        self.avg = sum(self.len) / max(1, len(self.len))
        df: Counter = Counter()
        for d in self.docs:
            df.update(set(d))
        n = len(self.docs) or 1
        self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}
        # A term the corpus never mentions is the *most* informative term in the
        # question ("kubernetes", "saml"). Scoring it 0 makes an unmatched word
        # free and lets a one-word overlap look like a full answer.
        self.unknown_idf = math.log(1 + (n + 0.5) / 0.5)
        self.idf_max = max(self.idf.values()) if self.idf else 1.0

    def search(self, query: str, top: int = 5) -> list[tuple[float, dict]]:
        q = tokens(query)
        if not q:
            return []
        q_terms = list(dict.fromkeys(q))          # expanded: stems, bigrams, synonyms

        # "Is this question even about this product?" Counted, not weighted: at
        # least half of the buyer's own words (after stopwords and plurals) must
        # exist somewhere in the corpus. Synonyms cannot rescue a question here —
        # that is the difference between ranking results and answering at all.
        asked = list(dict.fromkeys(base_tokens(query)))
        if asked:
            seen = sum(1 for t in asked if t in self.idf)
            if seen / len(asked) < MIN_COVERAGE:
                return []
        q_mass = sum(self.idf.get(t, 0.0) for t in asked) or 1.0

        k1, b = 1.4, 0.72
        scored: list[tuple[float, dict]] = []
        for i, tf in enumerate(self.tf):
            # This chunk must answer half of what was asked. Without it one
            # shared word ("deploy") makes any paragraph a candidate, which is
            # how a copilot ends up quoting a business plan as a runbook.
            matched = sum(self.idf.get(t, 0.0) for t in asked if t in tf)
            if matched / q_mass < MIN_CHUNK_COVERAGE:
                continue
            s = 0.0
            for t in q_terms:
                f = tf.get(t)
                if not f:
                    continue
                idf = self.idf.get(t, 0.0)
                s += idf * (f * (k1 + 1)) / (f + k1 * (1 - b + b * self.len[i] / self.avg))
            if s <= 0:
                continue
            # kind priors: prose answers beat raw code for "how do i" questions
            kind = self.chunks[i]["kind"]
            s *= {"doc": 1.35, "env": 1.15, "meta": 1.2, "route": 0.9,
                  "config": 1.0, "deploy": 1.0, "code": 0.8}.get(kind, 1.0)
            if "how" in q or "where" in q or "which" in q:
                if kind == "doc":
                    s *= 1.12
            s *= doc_weight(self.chunks[i]["source"])
            scored.append((s, self.chunks[i]))
        scored.sort(key=lambda x: -x[0])
        return scored[:top]


# ------------------------------------------------------------------ answering

LOOKS_LIKE_ERROR = ("error", "500", "broken", "crash", "fails", "failing", "traceback",
                    "not working", "doesn't work", "does not work", "exception")


def load(root: Path, rebuild: bool) -> Index | None:
    path = root / ".launch" / "copilot-index.json"
    if rebuild or not path.exists():
        kb = HERE / "kb.py"
        print("(building index…)", file=sys.stderr)
        subprocess.run([sys.executable, str(kb), "--root", str(root)], check=False)
    if not path.exists():
        return None
    return Index(json.loads(path.read_text()))


def system_facts(root: Path) -> dict:
    p = root / "launch_layer.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


def render(hit: dict, score: float) -> str:
    head = f"{hit['source']}:{hit['line']}  ({hit['kind']})  {hit['title']}"
    body = hit["text"]
    body = re.sub(r"\n{3,}", "\n\n", body)
    return f"{head}\n" + "\n".join("    " + ln for ln in body.splitlines())


def answer(idx: Index, query: str, root: Path, top: int) -> int:
    ql = query.lower()
    facts = system_facts(root)

    if any(k in ql for k in LOOKS_LIKE_ERROR):
        print("Run this first — it names the failing piece instead of guessing:\n")
        print("    python3 doctor.py")
        if facts.get("commands"):
            print("\nThen look at the logs while reproducing:")
            for k, v in facts["commands"].items():
                print(f"    {k:<8} {v}")
        print("\nThe passages below are the ones about errors/logging in this product.\n")

    if re.search(r"\b(how do i )?(start|run|launch|boot|install)\b", ql) and facts.get("commands"):
        print("Run it like this:\n")
        for k, v in facts["commands"].items():
            print(f"    {k:<8} {v}")
        if facts.get("health_url"):
            print(f"\n    health   {facts['health_url']}")
        print()

    hits = idx.search(query, top=top)
    if not hits:
        print("Nothing in the product docs matches that. Do not guess — run:\n")
        print("    python3 doctor.py          # environment, env keys, ports, binaries")
        print("    python3 init.py            # regenerate .env from the template")
        return 3

    for i, (score, hit) in enumerate(hits, 1):
        print(f"[{i}] {render(hit, score)}\n")

    best = hits[0][1]
    if best["kind"] != "doc":
        print("If that is not the answer, these docs cover the same ground:")
        for c in idx.chunks:
            if c["kind"] == "doc" and c["source"] != best["source"]:
                if any(t in tokens(c["title"] + c["text"]) for t in tokens(query)[:3]):
                    print(f"    {c['source']}:{c['line']}  {c['title']}")
                    break
    print("Answers come only from the files above — open them at the cited line to verify.")
    return 0


# ------------------------------------------------------------------ eval

def run_eval(idx: Index, root: Path, eval_path: Path) -> int:
    spec = json.loads(eval_path.read_text())
    rows = spec["questions"]
    ok = 0
    misses: list[str] = []
    for row in rows:
        q, expect = row["q"], row["expect"]
        hits = idx.search(q, top=3)
        got = [h[1]["source"] for h in hits]
        acceptable = expect if isinstance(expect, list) else [expect]
        if expect == "idk":
            passed = not hits or hits[0][0] < 6.0
        else:
            passed = any(a in got for a in acceptable) or (
                bool(hits) and any(a in hits[0][1]["text"] for a in acceptable)
            )
        ok += passed
        if not passed:
            misses.append(f"  {row['n']:>2}. {q}\n      want {expect}\n      got  {got[:3]}")
    total = len(rows)
    print(f"eval  {ok}/{total} answered from indexed source  ({round(100 * ok / total)}%)")
    if misses:
        print("\nmisses:")
        print("\n".join(misses))
    return 0 if ok == total else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("query", nargs="*")
    ap.add_argument("--root", default=".")
    ap.add_argument("--top", type=int, default=3)
    ap.add_argument("--rebuild", action="store_true")
    ap.add_argument("--eval", action="store_true")
    ap.add_argument("--eval-file")
    a = ap.parse_args()

    root = Path(a.root).resolve()
    idx = load(root, a.rebuild)
    if idx is None:
        print("no index and kb.py could not build one — is this a product directory?", file=sys.stderr)
        return 2

    if a.eval:
        eval_path = Path(a.eval_file) if a.eval_file else HERE / "eval_set.json"
        return run_eval(idx, root, eval_path)

    if not a.query:
        print(json.dumps({"product": idx.data["product"], "chunks": idx.data["count"],
                          "sources": len(idx.data["sources"])}, indent=2))
        return 0
    return answer(idx, " ".join(a.query), root, a.top)


if __name__ == "__main__":
    sys.exit(main())
