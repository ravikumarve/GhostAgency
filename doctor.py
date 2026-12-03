#!/usr/bin/env python3
"""
doctor.py — Launch Standard gate #1: deterministic pre-flight check.

No LLM. Runs in under a second, on a clean machine, before the buyer has
asked a single question. Prints a redacted support bundle they can paste
into chat, so support stops being a guessing game.

Drop `launch_layer.json` in the product root, then:

    python3 doctor.py                 # human summary
    python3 doctor.py --json          # machine output
    python3 doctor.py --offline       # skip network health probe
    python3 doctor.py --bundle out.json

Exit codes: 0 = ok (warnings allowed), 1 = at least one FAIL.
Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import sys
import time
from pathlib import Path

# gate #0 rules, duplicated on purpose: doctor is copied into the product, where
# clean_bundle.py does not ship. A silently disabled check is worse than none.
BLOCK_DIRS = {
    "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".git",
    "node_modules", ".venv", "venv", ".next", ".ipynb_checkpoints", ".tox",
    "htmlcov", ".cache", ".parcel-cache", ".turbo", "coverage",
}
BLOCK_FILES = {".DS_Store", "Thumbs.db", ".coverage", "coverage.xml"}
BLOCK_SUFFIXES = (".pyc", ".pyo", ".log", ".sqlite", ".sqlite3", ".db")
ENV_ALLOWED = (".example", ".sample", ".template", ".dist", ".local.example")


def _is_env(rel: str) -> bool:
    base = os.path.basename(rel)
    if base == ".env":
        return True
    if base.startswith(".env.") and not any(base.endswith(a) for a in ENV_ALLOWED):
        return True
    return False


def classify(rel: str) -> str | None:
    """Why this path must not ship, or None if it is fine."""
    rel = rel.replace("\\", "/")
    parts = rel.split("/")
    for part in parts[:-1]:
        if part in BLOCK_DIRS:
            return f"blocked directory: {part}"
    base = parts[-1]
    if base in BLOCK_FILES:
        return f"blocked file: {base}"
    if base.endswith(BLOCK_SUFFIXES):
        return f"blocked extension: {base.rsplit('.', 1)[-1]}"
    if _is_env(rel):
        return "shipped .env (only .env.example may ship)"
    return None

C_OK, C_WARN, C_FAIL = "\033[32m", "\033[33m", "\033[31m"
C_OFF = "\033[0m"
SYMBOL = {"pass": "OK  ", "warn": "WARN", "fail": "FAIL"}

DEFAULTS = {
    "product": "unnamed",
    "requires_python": "3.10",
    "required_files": ["README.md", "LICENSE", ".env.example"],
    "env_file": ".env",
    "env_example": ".env.example",
    "env_required": [],
    "env_any_of": [],
    "env_optional": [],
    "ports": [],
    "binaries": [],
    "deploy": [],
    "health_url": None,
    "commands": {},
}


def load_config(root: Path) -> dict:
    cfg = dict(DEFAULTS)
    for name in ("launch_layer.json", ".launch_layer.json"):
        p = root / name
        if p.exists():
            cfg.update(json.loads(p.read_text()))
            cfg["_config_path"] = str(p)
            return cfg
    cfg["_config_path"] = None
    return cfg


def parse_env(path: Path) -> dict:
    out = {}
    if not path.exists():
        return out
    for raw in path.read_text(errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip().strip('"').strip("'")
        out[k.strip()] = v
    return out


def check_python(requires: str) -> dict:
    have = sys.version_info
    try:
        want = tuple(int(x) for x in requires.split(".")[:2])
    except ValueError:
        want = (3, 10)
    ok = have[:2] >= want
    return {
        "id": "python", "status": "pass" if ok else "fail",
        "detail": f"running {have.major}.{have.minor}.{have.micro}, requires >= {requires}",
        "fix": None if ok else f"install Python {requires}+ or create a venv with it",
    }


def check_files(root: Path, files: list[str]) -> dict:
    missing = [f for f in files if not (root / f).exists()]
    return {
        "id": "files", "status": "fail" if missing else "pass",
        "detail": "all present" if not missing else f"missing: {', '.join(missing)}",
        "fix": None if not missing else "re-download the bundle; the archive is incomplete",
    }


def check_bundle(root: Path) -> dict:
    bad = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in BLOCK_DIRS]
        for f in filenames:
            rel = os.path.relpath(os.path.join(dirpath, f), root)
            reason = classify(rel)
            if reason and not rel.startswith(".launch"):
                bad.append(f"{rel} ({reason})")
    return {
        "id": "hygiene", "status": "warn" if bad else "pass",
        "detail": "clean working tree" if not bad else f"{len(bad)} artefact(s), e.g. {bad[0]}",
        "fix": None if not bad else "safe to ignore locally; must not be present in the shipped zip",
    }


def check_env(root: Path, cfg: dict) -> list[dict]:
    results = []
    env_path = root / cfg["env_file"]
    example_path = root / cfg["env_example"]
    env = parse_env(env_path)
    example = parse_env(example_path)

    if not env_path.exists():
        results.append({
            "id": "env.file", "status": "fail",
            "detail": f"{cfg['env_file']} not found",
            "fix": f"copy {cfg['env_example']} to {cfg['env_file']} and fill it in",
        })
    else:
        mock = cfg.get("mock_fallback") or {}
        mock_key = mock.get("key")
        mock_on = bool(mock_key and env.get(mock_key, "").strip().lower() in {"true", "1", "yes"})
        missing = [k for k in cfg["env_required"] if not env.get(k)]
        if not mock_on:
            for group in cfg["env_any_of"]:
                if not any(env.get(k) for k in group):
                    missing.append("one of (" + ", ".join(group) + ")")
        detail = "all set" if not missing else f"missing or empty: {', '.join(missing)}"
        if not missing and mock_on:
            detail = f"mock mode active ({mock_key})"
        results.append({
            "id": "env.required", "status": "fail" if missing else "pass",
            "detail": detail,
            "fix": None if not missing else f"edit {cfg['env_file']} and set the key(s) above",
        })

    drift = [k for k in env if k not in example and not k.startswith("_")]
    results.append({
        "id": "env.drift", "status": "warn" if drift else "pass",
        "detail": "no undocumented keys" if not drift else f"{len(drift)} key(s) not in {cfg['env_example']}: {', '.join(drift[:5])}",
        "fix": None if not drift else "add them to the example file so the next reader can find them",
    })
    return results


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def check_ports(cfg: dict) -> dict:
    busy = [p for p in cfg["ports"] if not port_free(p)]
    return {
        "id": "ports", "status": "warn" if busy else "pass",
        "detail": "all free" if not busy else f"in use: {', '.join(map(str, busy))}",
        "fix": None if not busy else "stop the process using it, or change the port in your config",
    }


def check_deploy(root: Path, cfg: dict) -> dict:
    found = [d for d in cfg["deploy"] if (root / d).exists()]
    wanted = cfg["deploy"]
    if not wanted:
        return {"id": "deploy", "status": "warn", "detail": "no deploy descriptor declared", "fix": None}
    ok = len(found) == len(wanted)
    return {
        "id": "deploy", "status": "pass" if ok else "warn",
        "detail": f"found: {', '.join(found) or 'none'}",
        "fix": None if ok else "restore the deploy descriptor or deploy manually",
    }


def check_health(url: str | None, offline: bool) -> dict | None:
    if not url:
        return None
    if offline:
        return {"id": "health", "status": "warn", "detail": "skipped (--offline)", "fix": None}
    import urllib.error
    import urllib.request

    t0 = time.time()
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            ms = int((time.time() - t0) * 1000)
            ok = 200 <= r.status < 300
            return {
                "id": "health", "status": "pass" if ok else "warn",
                "detail": f"{url} -> {r.status} in {ms}ms",
                "fix": None if ok else "the app answered but not with a 2xx; check its logs",
            }
    except Exception as e:
        return {
            "id": "health", "status": "warn",
            "detail": f"{url} not reachable ({type(e).__name__})",
            "fix": "start the app first, then re-run doctor",
        }


def redacted_env(root: Path, cfg: dict) -> dict:
    env = parse_env(root / cfg["env_file"])
    out = {}
    for k, v in env.items():
        if not v:
            out[k] = "(empty)"
        elif re.search(r"KEY|SECRET|TOKEN|PASSWORD|PASS|DSN|URL", k):
            out[k] = f"(set, {len(v)} chars)"
        else:
            out[k] = v if len(v) < 40 else f"(set, {len(v)} chars)"
    return out


def check_binaries(cfg: dict) -> dict | None:
    """External programs the app shells out to. Missing ones are silent runtime
    failures (pdf2image without poppler, ffmpeg, tesseract), so name them up front."""
    wanted = cfg.get("binaries") or []
    if not wanted:
        return None
    missing, present = [], []
    for b in wanted:
        name = b["name"] if isinstance(b, dict) else str(b)
        (present if shutil.which(name) else missing).append(name)
    if not missing:
        return {"id": "binaries", "status": "pass", "detail": f"found: {', '.join(present)}", "fix": None}
    why = next((b.get("why") for b in wanted if isinstance(b, dict) and b["name"] in missing and b.get("why")), None)
    return {
        "id": "binaries", "status": "warn",
        "detail": f"not on PATH: {', '.join(missing)}" + (f" — {why}" if why else ""),
        "fix": (next((b.get("fix") for b in wanted if isinstance(b, dict) and b["name"] in missing and b.get("fix")), None)
                or "install it with your system package manager, then re-run doctor"),
    }


def run(root: Path, cfg: dict, offline: bool) -> dict:
    checks = [
        check_python(cfg["requires_python"]),
        check_files(root, cfg["required_files"]),
        check_bundle(root),
        *check_env(root, cfg),
        check_ports(cfg),
        check_deploy(root, cfg),
    ]
    b = check_binaries(cfg)
    if b:
        checks.append(b)
    h = check_health(cfg.get("health_url"), offline)
    if h:
        checks.append(h)
    fails = sum(1 for c in checks if c["status"] == "fail")
    warns = sum(1 for c in checks if c["status"] == "warn")
    return {
        "product": cfg["product"],
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "platform": f"{sys.platform} python {sys.version.split()[0]}",
        "cwd": str(root),
        "config": cfg.get("_config_path"),
        "checks": checks,
        "summary": {"fail": fails, "warn": warns, "pass": len(checks) - fails - warns},
        "verdict": "FAIL" if fails else ("WARN" if warns else "PASS"),
        "env_redacted": redacted_env(root, cfg),
        "commands": cfg.get("commands", {}),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--bundle", metavar="PATH")
    ap.add_argument("--root", default=".")
    ap.add_argument("--no-color", action="store_true")
    a = ap.parse_args()

    root = Path(a.root).resolve()
    cfg = load_config(root)
    report = run(root, cfg, a.offline)

    if a.bundle or not a.json:
        out = Path(a.bundle) if a.bundle else root / ".launch" / "doctor-report.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2))
        report["_bundle_path"] = str(out)

    if a.json:
        print(json.dumps(report, indent=2))
        return 1 if report["summary"]["fail"] else 0

    use = not a.no_color and sys.stdout.isatty()
    paint = (lambda s, c: f"{c}{s}{C_OFF}") if use else (lambda s, c: s)
    print(f"\ndoctor  {report['product']}  ({report['platform']})")
    print("-" * 66)
    for c in report["checks"]:
        col = {"pass": C_OK, "warn": C_WARN, "fail": C_FAIL}[c["status"]]
        print(f"  {paint(SYMBOL[c['status']], col)}  {c['id']:<14} {c['detail']}")
        if c["status"] != "pass" and c.get("fix"):
            print(f"        -> {c['fix']}")
    s = report["summary"]
    print("-" * 66)
    print(f"  {report['verdict']}   {s['pass']} pass / {s['warn']} warn / {s['fail']} fail")
    if report["commands"]:
        print("\n  next steps:")
        for label, cmd in report["commands"].items():
            print(f"    {label:<10} {cmd}")
    print(f"\n  support bundle: {report.get('_bundle_path')} (redacted, safe to share)\n")
    return 1 if s["fail"] else 0


if __name__ == "__main__":
    sys.exit(main())
