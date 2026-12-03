"""End-to-end tests covering real template rendering, all 12 API execute routes, and CRUD."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from ghostagency.api.main import create_app
from ghostagency.core import settings_db
from ghostagency.core.agent_registry import AGENT_REGISTRY


@pytest.fixture
def client():
    return TestClient(create_app())


def test_all_12_agents_execute_via_api(client):
    """Every registered agent executes via POST /api/v1/agents/{slug}/execute."""
    with (
        patch("ghostagency.api.middleware.auth.validate_license_key", return_value=True),
        patch("ghostagency.core.base_agent.AIAgent._call_llm", return_value="OK from agent"),
    ):
        for slug in AGENT_REGISTRY:
            resp = client.post(
                f"/api/v1/agents/{slug}/execute",
                json={"input": "Test prompt for agent", "client_name": "E2ECorp"},
                headers={"Authorization": "Bearer test-key"},
            )
            assert resp.status_code == 200, f"{slug} failed: {resp.text}"
            data = resp.json()
            assert data["agent"] == slug
            assert data["result"] == "OK from agent"


def test_all_pages_render_real_templates_cleanly(client):
    """All HTML pages render without Jinja errors, missing counts, or 500s."""
    for path in ["/", "/dashboard", "/agents", "/clients", "/stats", "/settings"]:
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} returned {resp.status_code}"
        assert "GHOST AGENCY" in resp.text

    settings_html = client.get("/settings").text
    assert "12 Agents" in settings_html
    assert "Across 10 squads" in settings_html

    agents_html = client.get("/agents?squad=support").text
    assert "support-tier1" in agents_html
    assert "SHOWING 3 OF 12 AGENTS" in agents_html


def test_clients_crud_and_stats_export(client):
    """Client creation/deletion persists and stats period/export endpoints work."""
    resp = client.post(
        "/clients/add",
        data={"client_name": "E2E Client Co", "plan": "business", "agent_count": "4"},
        follow_redirects=False,
    )
    assert resp.status_code == 303

    clients = settings_db.list_clients()
    created = [c for c in clients if c["name"] == "E2E Client Co"]
    assert len(created) == 1

    del_resp = client.post(f"/clients/{created[0]['id']}/delete", follow_redirects=False)
    assert del_resp.status_code == 303
    assert all(c["name"] != "E2E Client Co" for c in settings_db.list_clients())

    csv_resp = client.get("/stats/export?period=7d&format=csv")
    assert csv_resp.status_code == 200
    assert "squad,requests" in csv_resp.text

    json_resp = client.get("/stats/export?period=24h&format=json")
    assert json_resp.status_code == 200
    assert json_resp.json()["period"] == "24h"


def test_dashboard_agent_playground_endpoint(client):
    """Dashboard agent execution endpoint works in mock mode."""
    settings_db.set("ghost_mock_ai", "true")
    try:
        resp = client.post(
            "/dashboard/agents/sales-qualification/execute",
            json={"input": "Acme Corp, CTO, $50k budget", "client_name": "Demo"},
        )
        assert resp.status_code == 200
        assert "[MOCK]" in resp.json()["result"]
    finally:
        settings_db.delete("ghost_mock_ai")
