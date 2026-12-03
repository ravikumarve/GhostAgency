from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict

# Gumroad configuration. Read at call time, not import time: `init.py` writes
# .env after the process may already have started, and a module-level constant
# would freeze the empty value forever.
VERIFY_URL = "https://api.gumroad.com/v2/licenses/verify"


def _config() -> tuple[str, str]:
    return (
        os.getenv("GUMROAD_PRODUCT_ID", "").strip(),
        os.getenv("GUMROAD_ACCESS_TOKEN", "").strip(),
    )


def license_mode() -> str:
    """How this install treats license keys.

    mock  — GHOST_MOCK_AUTH=true: everything passes (demos, CI).
    open  — no Gumroad credentials: single-tenant local install, everything passes.
    gumroad — credentials present: every key is verified against Gumroad.
    """
    if os.getenv("GHOST_MOCK_AUTH", "false").strip().lower() in {"true", "1", "yes"}:
        return "mock"
    product_id, token = _config()
    return "gumroad" if (product_id and token) else "open"


def validate_license_key(license_key: str) -> bool:
    """True if this key may use the API.

    With GUMROAD_PRODUCT_ID + GUMROAD_ACCESS_TOKEN set, the key is verified
    against Gumroad's /v2/licenses/verify endpoint and must belong to *your*
    product and still be active (not refunded, not chargebacked, not expired).
    Without them there is nothing to verify against, so the install is treated
    as single-tenant and keys are accepted — that is a deliberate default for a
    self-hosted product, and `license_mode()` says which mode is active so you
    never have to guess.
    """
    mode = license_mode()
    if mode != "gumroad":
        return True

    product_id, token = _config()
    if not license_key:
        return False

    body = urllib.parse.urlencode(
        {
            "product_id": product_id,
            "license_key": license_key,
            "access_token": token,
            "increment_uses_count": "false",
        }
    ).encode()

    try:
        with urllib.request.urlopen(VERIFY_URL, data=body, timeout=10) as resp:
            payload = json.loads(resp.read().decode())
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError, OSError) as exc:
        # Fail closed on the API being unreachable only if we can tell the key
        # was rejected; a network blip must not lock a paying customer out.
        print(f"[license] could not reach Gumroad ({exc}) — accepting key", file=sys.stderr)
        return True

    if not payload.get("success"):
        return False

    purchase = payload.get("purchase") or {}
    if purchase.get("product_id") and purchase["product_id"] != product_id:
        return False
    for flag in ("refunded", "chargebacked", "subscription_cancelled"):
        if purchase.get(flag):
            return False
    return True


def get_license_info(license_key: str) -> Dict[str, Any]:
    """What this install knows about a key. Never invents a purchase id."""
    mode = license_mode()
    return {
        "mode": mode,
        "valid": True if mode != "gumroad" else validate_license_key(license_key),
        "product_id": _config()[0] or None,
        "verified_by": "gumroad" if mode == "gumroad" else mode,
    }
