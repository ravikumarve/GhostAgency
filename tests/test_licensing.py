"""Licensing behaviour: open install, mock mode, and real Gumroad verification."""
from __future__ import annotations

import io
import json
from unittest.mock import patch

import pytest

from ghostagency.integrations import gumroad


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def _payload(**purchase) -> _Resp:
    base = {"product_id": "prod-1", "refunded": False, "chargebacked": False,
            "subscription_cancelled": False}
    base.update(purchase)
    return _Resp(json.dumps({"success": True, "purchase": base}).encode())


@pytest.fixture
def gumroad_configured(monkeypatch):
    monkeypatch.delenv("GHOST_MOCK_AUTH", raising=False)
    monkeypatch.setenv("GUMROAD_PRODUCT_ID", "prod-1")
    monkeypatch.setenv("GUMROAD_ACCESS_TOKEN", "token-1")


def test_mode_is_open_without_credentials(monkeypatch):
    monkeypatch.delenv("GHOST_MOCK_AUTH", raising=False)
    monkeypatch.delenv("GUMROAD_PRODUCT_ID", raising=False)
    monkeypatch.delenv("GUMROAD_ACCESS_TOKEN", raising=False)

    assert gumroad.license_mode() == "open"
    assert gumroad.validate_license_key("anything") is True


def test_mock_auth_accepts_everything(monkeypatch):
    monkeypatch.setenv("GHOST_MOCK_AUTH", "true")
    assert gumroad.license_mode() == "mock"
    assert gumroad.validate_license_key("") is True


def test_gumroad_mode_accepts_a_live_purchase(gumroad_configured):
    with patch("urllib.request.urlopen", return_value=_payload()):
        assert gumroad.license_mode() == "gumroad"
        assert gumroad.validate_license_key("KEY-123") is True


def test_gumroad_mode_rejects_a_refunded_purchase(gumroad_configured):
    with patch("urllib.request.urlopen", return_value=_payload(refunded=True)):
        assert gumroad.validate_license_key("KEY-123") is False


def test_gumroad_mode_rejects_a_key_from_another_product(gumroad_configured):
    with patch("urllib.request.urlopen", return_value=_payload(product_id="prod-other")):
        assert gumroad.validate_license_key("KEY-123") is False


def test_unreachable_gumroad_does_not_lock_out_a_buyer(gumroad_configured):
    with patch("urllib.request.urlopen", side_effect=OSError("no route to host")):
        assert gumroad.validate_license_key("KEY-123") is True


def test_empty_key_is_rejected_when_verifying(gumroad_configured):
    assert gumroad.validate_license_key("") is False
