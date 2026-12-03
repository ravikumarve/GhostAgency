#!/usr/bin/env python3
"""Build Cloudflare Workers static assets (.cf-out/) for GhostAgency."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from ghostagency.api.main import create_app  # noqa: E402

OUT_DIR = ROOT / ".cf-out"

CSP_VALUE = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com data:; img-src 'self' data: blob:; "
    "connect-src 'self'; frame-ancestors 'none';"
)

HEADERS_FILE = f"""/*
  X-Content-Type-Options: nosniff
  X-Frame-Options: DENY
  X-XSS-Protection: 0
  Referrer-Policy: strict-origin-when-cross-origin
  Permissions-Policy: geolocation=(), microphone=(), camera=()
  Content-Security-Policy: {CSP_VALUE}
"""


def main() -> int:
    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    client = TestClient(create_app())
    resp = client.get("/")
    if resp.status_code != 200:
        print(f"Failed to render landing page: {resp.status_code}", file=sys.stderr)
        return 1

    (OUT_DIR / "index.html").write_text(resp.text, encoding="utf-8")
    shutil.copytree(ROOT / "static", OUT_DIR / "static")
    (OUT_DIR / "_headers").write_text(HEADERS_FILE, encoding="utf-8")
    print(f"Cloudflare static assets built -> {OUT_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
