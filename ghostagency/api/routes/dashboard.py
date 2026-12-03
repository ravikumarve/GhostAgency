from __future__ import annotations

import csv
import io
import json
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel

from ghostagency.core import settings_db
from ghostagency.core.agent_registry import AGENT_REGISTRY, get_agent, list_agents
from ghostagency.core.config import GHOST_MOCK_AI, LLM_PROVIDER, LOG_DIR
from ghostagency.core.templates import shared_templates as templates

router = APIRouter(tags=["dashboard"])

MOCK_CLIENTS = [
    {
        "name": "Acme Corp",
        "plan": "enterprise",
        "agent_count": 15,
        "status": "active",
        "created_date": "2024-01-15",
    },
    {
        "name": "Beta Labs",
        "plan": "business",
        "agent_count": 8,
        "status": "active",
        "created_date": "2024-02-20",
    },
    {
        "name": "Gamma Tech",
        "plan": "starter",
        "agent_count": 3,
        "status": "trial",
        "created_date": "2024-03-10",
    },
    {
        "name": "Delta Solutions",
        "plan": "enterprise",
        "agent_count": 12,
        "status": "active",
        "created_date": "2024-01-28",
    },
]

_PLAN_PRICE = {
    "enterprise": 600.0,
    "business": 300.0,
    "starter": 150.0,
    "trial": 0.0,
}

_PERIOD_STATS = {
    "24h": {
        "label": "LAST 24 HOURS",
        "total_requests": 4280,
        "avg_response_time": 2.9,
        "p95_response_time": 7.4,
        "p50_response_time": 1.9,
        "p99_response_time": 11.2,
        "success_rate": 0.98,
        "failed_requests": 86,
        "escalations": 135,
        "escalation_rate": 0.0315,
        "peak_requests": 320,
        "avg_requests": 178,
        "series": [120, 145, 190, 240, 310, 320, 280, 230, 195, 210, 260, 290],
    },
    "7d": {
        "label": "LAST 7 DAYS",
        "total_requests": 29400,
        "avg_response_time": 3.1,
        "p95_response_time": 7.8,
        "p50_response_time": 2.0,
        "p99_response_time": 11.9,
        "success_rate": 0.975,
        "failed_requests": 735,
        "escalations": 940,
        "escalation_rate": 0.0320,
        "peak_requests": 340,
        "avg_requests": 175,
        "series": [3800, 4100, 4350, 4200, 4600, 4050, 4300],
    },
    "30d": {
        "label": "LAST 30 DAYS",
        "total_requests": 125000,
        "avg_response_time": 3.2,
        "p95_response_time": 8.1,
        "p50_response_time": 2.1,
        "p99_response_time": 12.5,
        "success_rate": 0.97,
        "failed_requests": 3750,
        "escalations": 4200,
        "escalation_rate": 0.0336,
        "peak_requests": 350,
        "avg_requests": 173,
        "series": [3100, 3400, 3900, 4200, 4000, 4500, 4800, 4400, 4700, 5100, 4900, 5200],
    },
    "90d": {
        "label": "LAST 90 DAYS",
        "total_requests": 362000,
        "avg_response_time": 3.3,
        "p95_response_time": 8.4,
        "p50_response_time": 2.2,
        "p99_response_time": 13.1,
        "success_rate": 0.968,
        "failed_requests": 11584,
        "escalations": 12400,
        "escalation_rate": 0.0343,
        "peak_requests": 385,
        "avg_requests": 168,
        "series": [32000, 35500, 38000, 41000, 39500, 43000, 44500, 42000, 46500],
    },
}


def simplify_for_template(obj: Any) -> Any:
    """Return context values unchanged for template rendering."""
    return obj


def get_real_agent_data() -> list[dict]:
    """Get real agent data from registry with status field added."""
    agents = list_agents()
    for agent in agents:
        agent["status"] = "online"
    return agents


def get_squad_data() -> list[dict]:
    """Derive squad list with counts from the real agent registry."""
    squad_counts: dict[str, int] = {}
    for agent_class in AGENT_REGISTRY.values():
        squad = getattr(agent_class, "squad", "unknown")
        squad_counts[squad] = squad_counts.get(squad, 0) + 1
    return [{"name": name, "count": count} for name, count in sorted(squad_counts.items())]


def _log_stats() -> tuple[str, list[dict]]:
    """Measure LOG_DIR size and collect the most recent structured log lines."""
    total_bytes = 0
    recent: list[dict] = []
    if LOG_DIR.exists():
        log_files = sorted(LOG_DIR.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in log_files:
            try:
                total_bytes += path.stat().st_size
            except OSError:
                continue
        for path in log_files[:8]:
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
                for line in reversed(lines[-5:]):
                    try:
                        entry = json.loads(line)
                        recent.append(entry)
                    except ValueError:
                        continue
            except OSError:
                continue
            if len(recent) >= 12:
                break

    if total_bytes < 1024:
        size_str = f"{total_bytes} B"
    elif total_bytes < 1024 * 1024:
        size_str = f"{total_bytes / 1024:.1f} KB"
    else:
        size_str = f"{total_bytes / (1024 * 1024):.1f} MB"
    return size_str, recent[:12]


def _render(template_name: str, context: dict[str, Any]) -> HTMLResponse:
    template = templates.get_template(template_name)
    return HTMLResponse(template.render(**context))


AGENT_LANDING_DATA = {
    "support-tier1": {
        "icon": "🎧",
        "description": (
            "Handles tier-1 support tickets, FAQs, and basic"
            " troubleshooting 24/7 from the client's knowledge base."
        ),
    },
    "support-tier2": {
        "icon": "🔧",
        "description": (
            "Resolves escalated technical issues, complex billing"
            " disputes, and advanced troubleshooting."
        ),
    },
    "support-billing": {
        "icon": "💳",
        "description": (
            "Manages subscription billing, invoice disputes,"
            " payment processing, and plan upgrades."
        ),
    },
    "sales-qualification": {
        "icon": "📈",
        "description": (
            "Qualifies inbound leads, runs personalized cold"
            " outreach, and books meetings onto calendars."
        ),
    },
    "content-social-media": {
        "icon": "📱",
        "description": (
            "Generates brand-aligned social posts, SEO blog content,"
            " and schedules multi-platform distribution."
        ),
    },
    "ops-executive-assistant": {
        "icon": "⚙️",
        "description": (
            "Acts as an executive assistant — handles scheduling,"
            " project routing, and cross-department workflows."
        ),
    },
    "data-research": {
        "icon": "📊",
        "description": (
            "Synthesizes market research, competitor benchmarks,"
            " and structured executive intelligence reports."
        ),
    },
    "dev-code-review": {
        "icon": "💻",
        "description": (
            "Reviews pull requests for bugs, security issues,"
            " performance bottlenecks, and code quality."
        ),
    },
    "finance-invoicing": {
        "icon": "🧾",
        "description": (
            "Drafts client invoices, categorizes expenses, and"
            " summarizes monthly financial positions."
        ),
    },
    "hr-recruiting": {
        "icon": "👥",
        "description": (
            "Screens resumes against role rubrics, drafts job"
            " descriptions, and coordinates onboarding checklists."
        ),
    },
    "legal-contract-review": {
        "icon": "⚖️",
        "description": (
            "Analyzes NDAs and service agreements for liability,"
            " risk flags, and negotiation points."
        ),
    },
    "custom-generic": {
        "icon": "🧩",
        "description": (
            "Configurable specialist built around bespoke"
            " client SOPs, prompts, and workflows."
        ),
    },
}


@router.get("/")
async def landing_page(request: Request):
    """Landing page (root)."""
    real_agents = get_real_agent_data()
    for agent in real_agents:
        slug = agent.get("slug", "")
        data = AGENT_LANDING_DATA.get(
            slug,
            {"icon": "🤖", "description": "Specialized AI agent for your clients."},
        )
        agent["icon"] = data["icon"]
        agent["description"] = data["description"]
    context = {
        "request": request,
        "total_agents": len(AGENT_REGISTRY),
        "agents": simplify_for_template(real_agents),
    }
    return _render("landing.html", context)


@router.get("/dashboard")
async def dashboard(request: Request):
    """Main dashboard page."""
    real_agents = get_real_agent_data()
    log_size, recent_logs = _log_stats()
    active_provider = (settings_db.get("llm_provider") or LLM_PROVIDER).upper()
    mock_ai = settings_db.get_bool("ghost_mock_ai", default=GHOST_MOCK_AI)
    recent_activity = [
        {
            "agent": item.get("agent", "agent"),
            "action": f"{item.get('event', 'interaction')} ({item.get('client', 'client')})",
            "timestamp": str(item.get("timestamp", ""))[:19].replace("T", " "),
        }
        for item in recent_logs[:5]
    ]
    if not recent_activity:
        recent_activity = [
            {
                "agent": "support-tier1",
                "action": "Handled support ticket #1234",
                "timestamp": "2 min ago",
            },
            {
                "agent": "sales-qualification",
                "action": "Qualified new lead",
                "timestamp": "5 min ago",
            },
            {
                "agent": "ops-executive-assistant",
                "action": "Scheduled meeting",
                "timestamp": "8 min ago",
            },
            {
                "agent": "content-social-media",
                "action": "Posted to Twitter",
                "timestamp": "15 min ago",
            },
            {
                "agent": "support-tier2",
                "action": "Escalated ticket #1235",
                "timestamp": "20 min ago",
            },
        ]
    context = {
        "request": request,
        "total_agents": len(AGENT_REGISTRY),
        "online_agents": len(real_agents),
        "offline_agents": 0,
        "squads": simplify_for_template(get_squad_data()),
        "performance": simplify_for_template(
            {
                "avg_response_time": 3.2,
                "success_rate": 0.97,
                "escalations": 42,
            }
        ),
        "recent_activity": simplify_for_template(recent_activity),
        "system_health": {
            "provider": active_provider,
            "mock_mode": mock_ai,
            "database": "CONNECTED",
            "log_size": log_size,
            "recent_logs": recent_logs,
        },
    }
    return _render("index.html", context)


@router.get("/dashboard/logs")
async def dashboard_logs():
    """Return recent JSONL log entries and size for the dashboard log viewer."""
    log_size, recent_logs = _log_stats()
    return JSONResponse({"log_size": log_size, "entries": recent_logs})


@router.get("/agents")
async def agents_page(
    request: Request, q: str = "", squad: str = "", status: str = ""
):
    """Agent management page."""
    all_agents = get_real_agent_data()
    filtered = all_agents
    if q.strip():
        needle = q.strip().lower()
        filtered = [
            a
            for a in filtered
            if needle in a["slug"].lower()
            or needle in a["display_name"].lower()
            or needle in a["squad"].lower()
        ]
    if squad.strip():
        filtered = [a for a in filtered if a["squad"].lower() == squad.strip().lower()]
    if status.strip():
        filtered = [a for a in filtered if a["status"].lower() == status.strip().lower()]

    context = {
        "request": request,
        "agents": simplify_for_template(filtered),
        "total_agents": len(AGENT_REGISTRY),
        "online_agents": len(all_agents),
        "squads": simplify_for_template([s["name"] for s in get_squad_data()]),
        "filter_q": q,
        "filter_squad": squad,
        "filter_status": status,
    }
    return _render("agents.html", context)


class DashboardExecuteRequest(BaseModel):
    """Body for interactive agent test execution from the dashboard."""

    input: str
    client_name: str = "DashboardDemo"


@router.post("/dashboard/agents/{agent_slug}/execute")
async def dashboard_execute_agent(agent_slug: str, payload: DashboardExecuteRequest):
    """Execute an agent from the dashboard UI playground."""
    try:
        agent_cls = get_agent(agent_slug)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Agent '{agent_slug}' not found")

    if not payload.input.strip():
        raise HTTPException(status_code=422, detail="Input prompt must not be empty")

    try:
        agent_instance = agent_cls(client_name=payload.client_name.strip() or "DashboardDemo")
        result = agent_instance.primary_action(payload.input.strip())
        return JSONResponse(
            {
                "agent": agent_slug,
                "display_name": agent_cls.display_name,
                "squad": agent_cls.squad,
                "result": result,
            }
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Agent execution failed: {exc}")


@router.get("/clients")
async def clients_page(request: Request):
    """Client management page."""
    clients = settings_db.list_clients()
    active_clients = sum(1 for c in clients if c.get("status") == "active")
    trial_clients = sum(1 for c in clients if c.get("status") == "trial")
    total_revenue = sum(
        _PLAN_PRICE.get(c.get("plan", "starter"), 150.0) * max(1, int(c.get("agent_count", 1)))
        for c in clients
        if c.get("status") != "trial"
    )
    context = {
        "request": request,
        "clients": simplify_for_template(clients),
        "active_clients": active_clients,
        "trial_clients": trial_clients,
        "total_revenue": total_revenue,
        "online_agents": len(AGENT_REGISTRY),
    }
    return _render("clients.html", context)


@router.post("/clients/add")
async def clients_add(request: Request):
    """Create a client from the dashboard form."""
    form = await request.form()
    name = str(form.get("client_name", "")).strip()
    plan = str(form.get("plan", "starter")).strip().lower()
    raw_count = str(form.get("agent_count", "1")).strip()
    try:
        agent_count = max(1, min(50, int(raw_count)))
    except ValueError:
        agent_count = 1
    if name:
        status_val = "trial" if plan == "trial" else "active"
        settings_db.add_client(name=name, plan=plan, agent_count=agent_count, status=status_val)
    return RedirectResponse(url="/clients", status_code=303)


@router.post("/clients/{client_id}/delete")
async def clients_delete(client_id: int):
    """Delete a client from the dashboard."""
    settings_db.delete_client(client_id)
    return RedirectResponse(url="/clients", status_code=303)


def _stats_payload(period: str) -> dict[str, Any]:
    p = period if period in _PERIOD_STATS else "30d"
    stats = dict(_PERIOD_STATS[p])
    factor = {"24h": 0.04, "7d": 0.25, "30d": 1.0, "90d": 2.9}[p]
    squad_performance = [
        {
            "name": "support",
            "requests": int(45000 * factor),
            "avg_response_time": 2.8,
            "success_rate": 0.98,
            "escalations": int(900 * factor),
        },
        {
            "name": "sales",
            "requests": int(28000 * factor),
            "avg_response_time": 4.2,
            "success_rate": 0.95,
            "escalations": int(1400 * factor),
        },
        {
            "name": "content",
            "requests": int(22000 * factor),
            "avg_response_time": 1.8,
            "success_rate": 0.99,
            "escalations": int(220 * factor),
        },
        {
            "name": "ops",
            "requests": int(15000 * factor),
            "avg_response_time": 5.1,
            "success_rate": 0.96,
            "escalations": int(600 * factor),
        },
        {
            "name": "data",
            "requests": int(8000 * factor),
            "avg_response_time": 6.3,
            "success_rate": 0.92,
            "escalations": int(640 * factor),
        },
        {
            "name": "dev",
            "requests": int(5000 * factor),
            "avg_response_time": 2.5,
            "success_rate": 0.99,
            "escalations": int(50 * factor),
        },
    ]
    top_agents = [
        {
            "name": "Support Tier 1",
            "squad": "support",
            "requests": int(12000 * factor),
            "success_rate": 0.99,
            "avg_response_time": 2.1,
        },
        {
            "name": "Social Media",
            "squad": "content",
            "requests": int(9500 * factor),
            "success_rate": 0.99,
            "avg_response_time": 1.5,
        },
        {
            "name": "Sales Qualification",
            "squad": "sales",
            "requests": int(8500 * factor),
            "success_rate": 0.96,
            "avg_response_time": 3.8,
        },
        {
            "name": "Executive Assistant",
            "squad": "ops",
            "requests": int(7200 * factor),
            "success_rate": 0.97,
            "avg_response_time": 4.2,
        },
        {
            "name": "Support Tier 2",
            "squad": "support",
            "requests": int(6800 * factor),
            "success_rate": 0.98,
            "avg_response_time": 3.5,
        },
    ]
    return {
        "period": p,
        "stats": stats,
        "squad_performance": squad_performance,
        "top_agents": top_agents,
    }


@router.get("/stats")
async def stats_page(request: Request, period: str = "30d"):
    """Usage statistics page."""
    data = _stats_payload(period)
    context = {
        "request": request,
        **data,
        "online_agents": len(AGENT_REGISTRY),
    }
    return _render("stats.html", context)


@router.get("/stats/export")
async def stats_export(period: str = "30d", format: str = "json"):
    """Export usage statistics as CSV or JSON."""
    data = _stats_payload(period)
    if format.lower() == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["squad", "requests", "avg_response_time_s", "success_rate", "escalations"])
        for row in data["squad_performance"]:
            writer.writerow(
                [
                    row["name"],
                    row["requests"],
                    row["avg_response_time"],
                    row["success_rate"],
                    row["escalations"],
                ]
            )
        return Response(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={
                "Content-Disposition": (
                    f"attachment; filename=ghostagency-stats-{data['period']}.csv"
                )
            },
        )
    return JSONResponse(
        content=data,
        headers={
            "Content-Disposition": (
                f"attachment; filename=ghostagency-stats-{data['period']}.json"
            )
        },
    )


# ---------------------------------------------------------------------------
# Settings page — persisted via SQLite
# ---------------------------------------------------------------------------


@router.get("/settings")
async def settings_page(request: Request):
    """Settings page — read values from DB (falls back to env vars)."""
    settings = settings_db.get_effective()
    context = {
        "request": request,
        "settings": simplify_for_template(settings),
        "saved": False,
        "total_agents": len(AGENT_REGISTRY),
        "online_agents": len(AGENT_REGISTRY),
        "squads": simplify_for_template(get_squad_data()),
    }
    return _render("settings.html", context)


@router.post("/settings")
async def settings_save(request: Request):
    """Save settings from form POST body."""
    form = await request.form()
    payload: dict[str, str] = {}
    for key in form:
        val = form.get(key)
        if val is not None and isinstance(val, str):
            payload[key.strip().lower()] = val.strip()

    if payload:
        settings_db.set_many(payload)

    settings = settings_db.get_effective()
    context = {
        "request": request,
        "settings": simplify_for_template(settings),
        "saved": True,
        "total_agents": len(AGENT_REGISTRY),
        "online_agents": len(AGENT_REGISTRY),
        "squads": simplify_for_template(get_squad_data()),
    }
    return _render("settings.html", context)
