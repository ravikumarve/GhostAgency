#!/usr/bin/env python3
"""
init.py — Launch Standard gate #3: one command to a running instance.

Writes .env files from their templates, generates the secrets a buyer would
otherwise have to invent, optionally installs dependencies and seeds demo data,
then hands off to doctor.py.

    python3 init.py                 # interactive, writes env, prints next steps
    python3 init.py --yes           # non-interactive, placeholders for missing keys
    python3 init.py --dry-run       # show the plan, change nothing
    python3 init.py --install       # also create venv and pip/npm install
    python3 init.py --seed          # also generate demo fixtures
    python3 init.py --force         # overwrite existing values (default: keep them)

Idempotent: running it twice never destroys a value the buyer already set.
Stdlib only. Configuration lives in the product's launch_layer.json under "init".
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

MASK = "********"


# ---------------------------------------------------------------- env utilities

def read_env_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    return path.read_text(errors="replace").splitlines()


def parse_env(lines: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


KEY_RE = re.compile(r"^(\s*)([A-Z0-9_]+)\s*=(.*)$")


def set_env(lines: list[str], key: str, value: str) -> tuple[list[str], bool]:
    """Replace an existing KEY= line in place, or append a new one. Returns (lines, changed)."""
    for i, line in enumerate(lines):
        m = KEY_RE.match(line)
        if m and m.group(2) == key:
            new = f"{m.group(1)}{key}={value}"
            if lines[i] == new:
                return lines, False
            lines[i] = new
            return lines, True
    if lines and lines[-1].strip():
        lines = lines + [""]
    lines = lines + [f"{key}={value}"]
    return lines, True


def gen_secret(method: str, nbytes: int) -> str:
    raw = secrets.token_bytes(nbytes)
    if method == "hex":
        return raw.hex()
    if method == "urlsafe":
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")
    if method == "base64":
        return base64.b64encode(raw).decode()
    raise ValueError(f"unknown method: {method}")


def mask(value: str) -> str:
    if not value:
        return "(empty)"
    return f"{value[:4]}{MASK}({len(value)})" if len(value) > 8 else MASK


# ---------------------------------------------------------------- env step

def do_env(spec: dict, root: Path, a, report: list) -> dict:
    src = root / spec["source"]
    dst = root / spec["target"]
    entry = {"source": spec["source"], "target": spec["target"], "set": [], "kept": [], "warn": []}

    if not src.exists():
        entry["warn"].append(f"template missing: {spec['source']}")
        report.append(entry)
        return entry

    template = read_env_lines(src)
    existing_lines = read_env_lines(dst)
    # Start from the template so its comments survive; overlay what's already there.
    base = list(template) if not existing_lines else list(existing_lines)
    values = parse_env(existing_lines) if existing_lines else parse_env(template)

    def resolve(key: str, gen_method: str | None, gen_bytes: int, prompt_spec: dict | None) -> None:
        current = values.get(key, "")
        if current and not a.force:
            entry["kept"].append(key)
            return
        if gen_method:
            vals = gen_secret(gen_method, gen_bytes)
            values[key] = vals
            entry["set"].append(key)
            print(f"    generated {key} = {mask(vals)}")
            return
        if prompt_spec and not a.yes and sys.stdin.isatty():
            label = prompt_spec.get("label", key)
            hint = prompt_spec.get("hint")
            print(f"\n    {label}" + (f"\n      get one: {hint}" if hint else ""))
            val = getpass.getpass("      value (blank to skip): ") if prompt_spec.get("secret") else input("      value (blank to skip): ")
            if val.strip():
                values[key] = val.strip()
                entry["set"].append(key)
                return
            if prompt_spec.get("required"):
                entry["warn"].append(f"{key} left empty (required)")
        elif prompt_spec and prompt_spec.get("required"):
            entry["warn"].append(f"{key} left empty (required) — rerun without --yes to fill it")

    for g in spec.get("generate", []):
        resolve(g["key"], g.get("method", "hex"), int(g.get("bytes", 32)), None)
    prompts = {p["key"]: p for p in spec.get("prompt", [])}
    for p in spec.get("prompt", []):
        resolve(p["key"], None, 0, prompts[p["key"]])
    for k, v in (spec.get("defaults") or {}).items():
        if not values.get(k) or a.force:
            values[k] = str(v)
            entry["set"].append(k)

    # Drop providers whose key is missing so the app doesn't warn on a config the
    # buyer never touched. Order is preserved; only unusable entries are removed.
    prune = spec.get("prune_providers")
    if prune:
        key = prune["key"]
        mapping = prune.get("map", {})
        declared = [p.strip() for p in (values.get(key) or "").split(",") if p.strip()]
        order = prune.get("order") or declared
        desired = order + [p for p in declared if p not in order]
        usable = [p for p in desired if not mapping.get(p) or values.get(mapping[p])]
        dropped = [p for p in desired if p not in usable]
        # "key": "EXTRACTION_PROVIDERS" holds a chain; "key": "LLM_PROVIDER" holds one name.
        target_value = usable[0] if prune.get("mode") == "single" and usable else ",".join(usable)
        if usable and (values.get(key) or "") != target_value:
            values[key] = target_value
            base, _ = set_env(base, key, values[key])
            entry["set"].append(key)
            extra = f" (dropped {', '.join(dropped)}: no key set)" if dropped else ""
            print(f"    {key}: {values[key]}{extra}")
            # A provider and a model are one decision. Leaving LLM_MODEL=gpt-4o
            # next to LLM_PROVIDER=ollama produces a 404 the moment the buyer
            # turns mock mode off, and they would have no reason to suspect the
            # wizard did it. Only touched when the provider itself changed.
            model = prune.get("model")
            if model:
                mkey = model.get("key", "LLM_MODEL")
                want = (model.get("map") or {}).get(values[key])
                if want and (values.get(mkey) or "") != want:
                    values[mkey] = want
                    base, _ = set_env(base, mkey, want)
                    entry["set"].append(mkey)
                    print(f"    {mkey}: {want}  (matches {values[key]})")

    for key in dict.fromkeys(entry["set"]):
        base, _ = set_env(base, key, values.get(key, ""))

    demo = spec.get("demo_license")
    if demo:
        secret_key = demo.get("secret_key", "LICENSE_KEY_HMAC_SECRET")
        hashes_key = demo.get("hashes_key", "VALID_LICENSE_HASHES")
        secret_val = parse_env(base).get(secret_key, values.get(secret_key, ""))
        if not secret_val:
            entry["warn"].append(f"demo_license skipped: {secret_key} is empty")
        elif not parse_env(base).get(hashes_key):
            key = f"{demo.get('key_prefix', 'DEMO')}-{secrets.token_hex(6).upper()}"
            digest = hmac.new(secret_val.encode(), key.encode(), hashlib.sha256).hexdigest()
            base, _ = set_env(base, hashes_key, digest)
            values[hashes_key] = digest
            entry["set"].append(hashes_key)
            entry["demo_license"] = key

    if not a.dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text("\n".join(base) + "\n")

    entry["changed"] = bool(entry["set"])
    report.append(entry)
    print(f"    {spec['target']}: {len(entry['set'])} set, {len(entry['kept'])} kept, "
          f"{len(entry['warn'])} warning(s)" + ("  [dry-run]" if a.dry_run else ""))
    return entry


# ---------------------------------------------------------------- install / seed

def run_cmd(cmd: list[str], cwd: Path, dry: bool, timeout: int = 900,
            env: dict | None = None) -> tuple[bool, str]:
    # A spec may need PYTHONPATH=. (a package imported from a script path) or a
    # mode flag; this keeps that out of the command string so Windows is not
    # asked to understand `PYTHONPATH=. python`.
    full_env = {**os.environ, **(env or {})}
    shown = " ".join(f"{k}={v}" for k, v in (env or {}).items())
    print(f"    $ {shown + ' ' if shown else ''}{' '.join(cmd)}   (in {cwd.name or '.'})")
    if dry:
        return True, "(dry-run)"
    try:
        p = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                           timeout=timeout, env=full_env)
        out = (p.stdout or "") + (p.stderr or "")
        return p.returncode == 0, out.strip().splitlines()[-1] if out.strip() else ""
    except FileNotFoundError as e:
        return False, f"not found: {e.filename}"
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout}s"


def do_install(specs: list[dict], root: Path, a, report: list) -> None:
    for s in specs:
        cwd = root / s.get("cwd", ".")
        guard = s.get("skip_if_exists")
        if guard and (root / guard).exists():
            print(f"    {s['name']}: skipped ({guard} exists)")
            report.append({"step": s["name"], "status": "skipped", "detail": f"{guard} exists"})
            continue
        if s.get("when_file") and not (root / s["when_file"]).exists():
            report.append({"step": s["name"], "status": "skipped", "detail": f"{s['when_file']} missing"})
            continue
        cmd0 = s["command"][0]
        on_path = shutil.which(cmd0) is not None
        local = (cwd / cmd0).exists() or (root / cmd0).exists()
        if not a.dry_run and not on_path and not local:
            msg = f"{cmd0} not found"
            if s.get("optional"):
                print(f"    {s['name']}: skipped ({msg})")
                report.append({"step": s["name"], "status": "skipped", "detail": msg})
                continue
            print(f"    {s['name']}: FAILED ({msg})")
            report.append({"step": s["name"], "status": "fail", "detail": msg})
            continue
        ok, detail = run_cmd(s["command"], cwd, a.dry_run, env=s.get("env"))
        report.append({"step": s["name"], "status": "ok" if ok else ("fail" if not s.get("optional") else "warn"),
                       "detail": detail})
        if not ok and not s.get("optional"):
            print(f"    {s['name']}: FAILED — {detail}")
            print("      fix that, then re-run: python3 init.py --install")
            return


def do_seed(spec: dict | None, root: Path, a, report: list) -> None:
    if not spec:
        return
    verify = spec.get("verify_path")
    if verify and (root / spec.get("cwd", ".") / verify).exists():
        print(f"    {spec['name']}: already present ({verify})")
        report.append({"step": spec["name"], "status": "skipped", "detail": "fixtures exist"})
        return
    cwd = root / spec.get("cwd", ".")
    ok, detail = run_cmd(spec["command"], cwd, a.dry_run, env=spec.get("env"))
    report.append({"step": spec["name"], "status": "ok" if ok else "warn", "detail": detail})
    if not ok:
        print(f"    {spec['name']}: skipped — {detail}")
        print("      the app runs without it; demo fixtures just need the extra dependencies")


# ---------------------------------------------------------------- main

def load_cfg(root: Path) -> dict:
    for name in ("launch_layer.json", ".launch_layer.json"):
        p = root / name
        if p.exists():
            return json.loads(p.read_text())
    return {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--yes", action="store_true", help="non-interactive")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="overwrite existing values")
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--seed", action="store_true")
    ap.add_argument("--no-doctor", action="store_true")
    a = ap.parse_args()

    root = Path(a.root).resolve()
    cfg = load_cfg(root)
    init = cfg.get("init") or {}
    product = cfg.get("product", root.name)

    print(f"\ninit  {product}   ({root})")
    print("-" * 66)

    if not init:
        print("  no 'init' block in launch_layer.json — nothing to do.")
        return 2

    py_ok = sys.version_info[:2] >= tuple(int(x) for x in cfg.get("requires_python", "3.10").split(".")[:2])
    print(f"  python {sys.version.split()[0]}  {'ok' if py_ok else 'TOO OLD, need ' + cfg.get('requires_python', '3.10')}")
    node = shutil.which("node")
    print(f"  node   {node or 'not found (only needed for the frontend)'}")

    report: list[dict] = []
    print("\n  environment files")
    for spec in init.get("env", []):
        do_env(spec, root, a, report)

    # A missing provider key is the #1 "it doesn't parse anything" ticket: the app
    # boots fine and fails on the first upload. Say it here, in plain words.
    blocker: list[str] = []
    env_target = root / cfg["env_file"] if cfg.get("env_file") else None
    env_now = parse_env(read_env_lines(env_target)) if env_target and env_target.exists() else {}
    def configured(value: str | None) -> bool:
        """'false' / '0' / '' are not configuration, they are the default spelled out."""
        return bool(value) and value.strip().lower() not in {"false", "0", "no", "none"}

    for key in cfg.get("env_required") or []:
        if not configured(env_now.get(key)):
            blocker.append(f"{key} is empty")
    for group in cfg.get("env_any_of") or []:
        if not any(configured(env_now.get(k)) for k in group):
            blocker.append("no AI provider key set — need one of: " + ", ".join(group))

    if a.install and init.get("install"):
        print("\n  dependencies")
        do_install(init["install"], root, a, report)

    if a.seed and init.get("seed"):
        print("\n  demo data")
        do_seed(init["seed"], root, a, report)

    # support bundle
    out = root / ".launch" / "init-report.json"
    if not a.dry_run:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"product": product, "root": str(root),
                                   "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                   "steps": report,
                                   "demo_licenses": [e.get("demo_license") for e in report if e.get("demo_license")]},
                                  indent=2))

    demo_keys = [e["demo_license"] for e in report if e.get("demo_license")]
    if demo_keys:
        print(f"\n  demo license key: {demo_keys[0]}")
        print("    (hash written to VALID_LICENSE_HASHES — paste this key in the app to test the gate)")

    warns = [w for e in report for w in e.get("warn", [])]
    if warns:
        print("\n  warnings")
        for w in dict.fromkeys(warns):
            print(f"    - {w}")

    mock = cfg.get("mock_fallback")
    if blocker and mock and env_target and not a.dry_run:
        env_target.parent.mkdir(parents=True, exist_ok=True)
        env_lines = read_env_lines(env_target)
        env_lines, _ = set_env(env_lines, mock["key"], str(mock.get("value", "true")))
        env_target.write_text("\n".join(env_lines) + "\n")
        print("\n  " + mock.get("message", f"no provider key — {mock['key']}=true so the demo still runs"))
        report.append({"step": "mock_fallback", "status": "warn",
                       "detail": f"{mock['key']}={mock.get('value', 'true')}"})
        blocker = []

    if blocker:
        print("\n  BLOCKED — the app will run but fail on the first upload")
        for b in blocker:
            print(f"    - {b}")
        print(f"    edit {cfg.get('env_file')} and set it, then re-run: python3 init.py")

    if init.get("run"):
        print("\n  run it")
        for r in init["run"]:
            cwd = r.get("cwd", ".")
            print(f"    {r['name']:<9} cd {cwd} && {' '.join(r['command'])}")
            if r.get("url"):
                print(f"    {'':<9} health: {r['url']}")

    if not a.no_doctor and not a.dry_run:
        doctor = Path(__file__).resolve().parent / "doctor.py"
        if doctor.exists():
            print()
            subprocess.run([sys.executable, str(doctor), "--root", str(root), "--offline"])

    if not a.install:
        print("\n  next: python3 init.py --install   (venv + deps)")
    if not a.seed and init.get("seed"):
        print("  next: python3 init.py --seed      (demo fixtures)")
    print(f"  report: {out}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
