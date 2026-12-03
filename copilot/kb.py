#!/usr/bin/env python3
"""
kb.py — build the copilot's knowledge index for one product.

The index is built from the product's own files, so the copilot can never answer
from anything the buyer cannot read. No network, no model, no dependencies.

    python3 kb.py --root /path/to/product          # writes .launch/copilot-index.json
    python3 kb.py --root . --stats                 # what went in

Sources, in priority order:
  *.md            docs, split per heading (a chunk is a section, not a whole file)
  *.py            module docstring, function/class docstrings, FastAPI routes
  *.tsx|*.ts      exported components/functions, route handlers, page titles
  *.yaml|*.yml    config files (comment blocks are kept — they are the docs)
  .env.example    one chunk per key, with the comment block above it
  launch_layer.json  commands, ports, health url, binaries
  Dockerfile / render.yaml / compose  deploy descriptors
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
import time
from pathlib import Path

SKIP_DIRS = {
    ".git", ".github", "node_modules", ".next", "dist", "build", "venv", ".venv",
    "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".launch",
    "coverage", ".turbo", ".idea", ".vscode",
    # tests document behaviour for us, not for the buyer: they win retrieval on
    # words like "settings" and "database" and quote code where prose belongs
    "tests", "test",
}
# Files written for the seller (or for an AI agent), not for the buyer.
# They drown out the real docs in retrieval and describe internal build history.
# A product extends this with "exclude" in launch_layer.json, so the index and
# the shipped zip always agree about what the buyer is allowed to see.
SKIP_FILES = {"AGENTS.md", "CLAUDE.md", "PROGRESS.md", "TODO.md", "launch_layer.json.bak"}


def product_excludes(root: Path) -> set[str]:
    for name in ("launch_layer.json", ".launch_layer.json"):
        cfg = root / name
        if cfg.exists():
            try:
                return set(json.loads(cfg.read_text()).get("exclude") or [])
            except Exception:
                return set()
    return set()


def _excluded(relpath: str, names: set[str]) -> bool:
    if not names:
        return False
    parts = relpath.replace("\\", "/").split("/")
    return parts[-1] in names or any(part in names for part in parts[:-1])

MAX_FILE_BYTES = 400_000
MAX_CHUNK_CHARS = 1_800

HEADING_RE = re.compile(r"^(#{1,4})\s+(.*\S)\s*$")
FENCE_RE = re.compile(r"^```")


def rel(root: Path, p: Path) -> str:
    try:
        return str(p.relative_to(root))
    except ValueError:
        return str(p)


def walk(root: Path) -> list[Path]:
    out: list[Path] = []
    exclude = product_excludes(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_DIRS and not d.startswith(".") and d not in exclude
        )
        for f in sorted(filenames):
            if f in SKIP_FILES:
                continue
            p = Path(dirpath) / f
            if _excluded(rel(root, p), exclude):
                continue
            try:
                if p.stat().st_size > MAX_FILE_BYTES:
                    continue
            except OSError:
                continue
            out.append(p)
    return out


def clip(text: str, limit: int = MAX_CHUNK_CHARS) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    nl = cut.rfind("\n")
    return (cut[:nl] if nl > limit * 0.6 else cut).rstrip() + "\n…"


# ------------------------------------------------------------------ markdown

def md_chunks(root: Path, path: Path) -> list[dict]:
    lines = path.read_text(errors="replace").splitlines()
    chunks: list[dict] = []
    stack: list[tuple[int, str]] = []          # (level, title)
    body: list[str] = []
    start = 1
    in_code = False

    def flush(end_line: int) -> None:
        nonlocal body, start
        text = "\n".join(body).strip()
        # A heading with no body ("## Start checklist" → next heading) is a
        # table of contents entry, not an answer. Tiny chunks also win BM25 on
        # length alone, which is how a section title outranks the actual steps.
        if len(text) < 80:
            body = []
            return
        if text:
            title = " › ".join(t for _, t in stack) or path.stem
            chunks.append({
                "kind": "doc", "source": rel(root, path), "title": title,
                "line": start, "text": clip(text),
            })
        body = []

    for i, line in enumerate(lines, 1):
        if FENCE_RE.match(line.strip()):
            in_code = not in_code
            body.append(line)
            continue
        m = None if in_code else HEADING_RE.match(line)
        if m:
            flush(i - 1)
            level = len(m.group(1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, m.group(2)))
            start = i
            body = [line]
        else:
            body.append(line)
    flush(len(lines))
    return chunks


# ------------------------------------------------------------------ python

def py_chunks(root: Path, path: Path) -> list[dict]:
    src = path.read_text(errors="replace")
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    lines = src.splitlines()
    chunks: list[dict] = []
    name = rel(root, path)

    def block(node) -> str:
        start = node.lineno
        end = getattr(node, "end_lineno", start)
        seg = "\n".join(lines[start - 1:end])
        return clip(seg)

    doc = ast.get_docstring(tree)
    if doc:
        chunks.append({"kind": "code", "source": name, "title": f"{path.name} — module",
                       "line": 1, "text": clip(doc)})

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            d = ast.get_docstring(node) or ""
            if not d and len(block(node).splitlines()) > 40:
                d = f"{node.name} (no docstring)"
            if d:
                chunks.append({"kind": "code", "source": name, "title": f"{node.name}()",
                               "line": node.lineno, "text": clip(d)})
            # routes: @router.get("/x") / @app.post("/x")
            for dec in getattr(node, "decorator_list", []):
                rp = route_path(dec)
                if rp:
                    sig = block(node)
                    doc_lines = d.strip().splitlines()
                    chunks.append({
                        "kind": "route", "source": name,
                        "title": f"{rp[0]} {rp[1]} — {node.name}",
                        "line": node.lineno,
                        "text": clip(f"{rp[0]} {rp[1]}\n\n" + (d or sig[:600])),
                    })
    return chunks


def route_path(dec: ast.AST) -> tuple[str, str] | None:
    if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
        return None
    try:
        method = dec.func.attr.upper()
    except AttributeError:
        return None
    if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        return None
    if not getattr(dec.func.value, "id", "").lower() in {"app", "router", "api"}:
        return None
    if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
        return method, dec.args[0].value
    return None


# ------------------------------------------------------------------ typescript

TS_DECL_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function|const|class)\s+([A-Za-z0-9_]+)"
)
TS_JSDOC_END = "*/"


def ts_chunks(root: Path, path: Path) -> list[dict]:
    lines = path.read_text(errors="replace").splitlines()
    chunks: list[dict] = []
    name = rel(root, path)
    i = 0
    while i < len(lines):
        m = TS_DECL_RE.match(lines[i])
        if not m:
            i += 1
            continue
        ident = m.group(1)
        # look back for a jsdoc block
        doc, line_no = "", i + 1
        j = i - 1
        if j >= 0 and lines[j].strip().endswith(TS_JSDOC_END):
            k = j
            while k >= 0 and "/**" not in lines[k]:
                k -= 1
            if k >= 0:
                doc = "\n".join(lines[k:j + 1]).strip()
                line_no = k + 1
        snippet_end = min(len(lines), i + 25)
        snippet = "\n".join(lines[i:snippet_end])
        text = (doc + "\n" + snippet) if doc else snippet
        if len(text.strip()) > 80:
            chunks.append({"kind": "code", "source": name, "title": ident,
                           "line": line_no, "text": clip(text)})
        i = snippet_end
    return chunks


# ------------------------------------------------------------------ env / yaml / json

def env_chunks(root: Path, path: Path) -> list[dict]:
    lines = path.read_text(errors="replace").splitlines()
    chunks: list[dict] = []
    name = rel(root, path)
    comment: list[str] = []
    c_start = 0
    for i, line in enumerate(lines, 1):
        s = line.strip()
        if s.startswith("#"):
            if not comment:
                c_start = i
            comment.append(s.lstrip("# ").strip())
            continue
        if not s:
            continue
        if "=" in s and not s.startswith("#"):
            key = s.split("=", 1)[0].strip()
            body = "\n".join(comment)
            text = f"{key}\n\n{body}".strip() if body else key
            chunks.append({"kind": "env", "source": name, "title": key,
                           "line": c_start or i, "text": clip(text)})
            comment = []
        else:
            comment = []
    return chunks


def yaml_chunks(root: Path, path: Path) -> list[dict]:
    text = path.read_text(errors="replace")
    name = rel(root, path)
    # split on top-level keys and on big comment blocks (they carry the guidance)
    blocks = re.split(r"\n(?=# ---|\n# ---)", text)
    chunks: list[dict] = []
    line = 1
    for b in blocks:
        b = b.strip()
        if b:
            chunks.append({"kind": "config", "source": name, "title": path.name,
                           "line": line, "text": clip(b)})
        line += b.count("\n") + 2
    if not chunks:
        chunks.append({"kind": "config", "source": name, "title": path.name, "line": 1,
                       "text": clip(text)})
    return chunks


def deploy_chunks(root: Path, path: Path) -> list[dict]:
    text = path.read_text(errors="replace")
    return [{"kind": "deploy", "source": rel(root, path), "title": path.name,
             "line": 1, "text": clip(text)}]


def config_chunks(root: Path, path: Path) -> list[dict]:
    """launch_layer.json → human sentences (commands, ports, health url, binaries)."""
    try:
        cfg = json.loads(path.read_text())
    except Exception:
        return []
    name = rel(root, path)
    out: list[dict] = []
    if cfg.get("commands"):
        body = "\n".join(f"- run {k}: {v}" for k, v in cfg["commands"].items())
        out.append({"kind": "meta", "source": name, "title": "commands",
                    "line": 1, "text": body})
    misc = []
    if cfg.get("health_url"):
        misc.append(f"- health endpoint: {cfg['health_url']}")
    if cfg.get("ports"):
        misc.append("- ports: " + ", ".join(map(str, cfg["ports"])))
    if cfg.get("env_file"):
        misc.append(f"- environment file: {cfg['env_file']} (template: {cfg.get('env_example')})")
    for b in cfg.get("binaries") or []:
        if isinstance(b, dict):
            misc.append(f"- external program: {b['name']} — {b.get('why', '')}. {b.get('fix', '')}")
    for spec in (cfg.get("init") or {}).get("env", []):
        misc.append(f"- init writes {spec.get('target')} from {spec.get('source')}")
    if misc:
        out.append({"kind": "meta", "source": name, "title": "system facts",
                    "line": 1, "text": "\n".join(misc)})
    return out


# ------------------------------------------------------------------ build

KIND_ORDER = {"doc": 0, "env": 1, "meta": 2, "route": 3, "config": 4, "deploy": 5, "code": 6}


def product_name(root: Path) -> str:
    for name in ("launch_layer.json", ".launch_layer.json"):
        cfg = root / name
        if cfg.exists():
            try:
                p = json.loads(cfg.read_text()).get("product")
                if p:
                    return str(p)
            except Exception:
                pass
    return root.name


def build(root: Path) -> dict:
    chunks: list[dict] = []
    for p in walk(root):
        suffix = p.suffix.lower()
        name = p.name
        try:
            if suffix in {".md", ".mdx"}:
                chunks += md_chunks(root, p)
            elif suffix == ".py":
                chunks += py_chunks(root, p)
            elif suffix in {".ts", ".tsx", ".jsx"}:
                chunks += ts_chunks(root, p)
            elif suffix in {".yaml", ".yml"}:
                chunks += yaml_chunks(root, p)
            elif name in {".env.example", ".env.template", ".env.sample", ".env.dist", ".env.local.example"}:
                chunks += env_chunks(root, p)
            elif name == "launch_layer.json":
                chunks += config_chunks(root, p)
            elif name in {"Dockerfile", "render.yaml", "compose.yaml", "docker-compose.yml",
                          "vercel.json", "fly.toml", "railway.json"}:
                chunks += deploy_chunks(root, p)
        except Exception as e:  # never let one odd file kill the index
            print(f"  ! skipped {rel(root, p)}: {e}", file=sys.stderr)

    for i, c in enumerate(chunks):
        c["id"] = f"c{i:04d}"
    chunks.sort(key=lambda c: (KIND_ORDER.get(c["kind"], 9), c["source"], c["line"]))
    for i, c in enumerate(chunks):
        c["id"] = f"c{i:04d}"

    return {
        "product": product_name(root),
        "root": str(root),
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "count": len(chunks),
        "sources": sorted({c["source"] for c in chunks}),
        "kinds": {k: sum(1 for c in chunks if c["kind"] == k) for k in KIND_ORDER},
        "chunks": chunks,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--out")
    ap.add_argument("--stats", action="store_true")
    a = ap.parse_args()

    root = Path(a.root).resolve()
    idx = build(root)
    out = Path(a.out) if a.out else root / ".launch" / "copilot-index.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(idx, indent=1))

    print(f"indexed {idx['count']} chunks from {len(idx['sources'])} files -> {out}")
    if a.stats:
        for k, v in idx["kinds"].items():
            if v:
                print(f"  {k:<7} {v}")
        print("  files:")
        for s in idx["sources"]:
            print(f"    {s}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
