from __future__ import annotations

from typing import Dict
from fastapi import APIRouter, HTTPException, status, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ghostagency.core.agent_registry import AGENT_REGISTRY
from ghostagency.api.middleware.auth import auth_scheme

router = APIRouter(tags=["squads"])


def _squash(value: str) -> str:
    """Compare roles the way a human types them: 'tier1', 'tier 1', 'Tier-1' are one thing."""
    return "".join(ch for ch in value.lower() if ch.isalnum())


def _matches_role(agent_role: str, slug: str, display_name: str) -> bool:
    role = _squash(agent_role)
    return bool(role) and (role in _squash(slug) or role in _squash(display_name))


@router.get("/squads")
async def list_squads(_: str = Depends(auth_scheme)) -> JSONResponse:
    """List all squads and their agent counts."""
    squad_counts: Dict[str, int] = {}

    for agent_class in AGENT_REGISTRY.values():
        squad = agent_class.squad
        squad_counts[squad] = squad_counts.get(squad, 0) + 1

    squads_list = []
    for squad, count in squad_counts.items():
        squads_list.append(
            {
                "name": squad,
                "agent_count": count,
                "display_name": squad.replace("_", " ").title(),
            }
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "squads": squads_list,
            "total_agents": sum(squad_counts.values()),
        },
    )


@router.get("/squads/{squad_name}")
async def get_squad_agents(squad_name: str, _: str = Depends(auth_scheme)) -> JSONResponse:
    """Get all agents in a specific squad."""
    squad_agents = []

    for slug, agent_class in AGENT_REGISTRY.items():
        if agent_class.squad == squad_name:
            squad_agents.append(
                {
                    "slug": slug,
                    "display_name": agent_class.display_name,
                    "price_tier": agent_class.price_tier,
                    "version": getattr(agent_class, "version", "1.0.0"),
                }
            )

    if not squad_agents:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Squad '{squad_name}' not found or has no agents",
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "squad": squad_name,
            "display_name": squad_name.replace("_", " ").title(),
            "agent_count": len(squad_agents),
            "agents": squad_agents,
        },
    )


class SquadExecuteRequest(BaseModel):
    """Body for POST /squads/{squad}/execute."""

    agent_role: str
    input: str
    client_name: str = "default-client"
    knowledge_base_path: str | None = None


@router.post("/squads/{squad_name}/execute")
async def execute_squad_agent(
    squad_name: str,
    payload: SquadExecuteRequest,
    _: str = Depends(auth_scheme),
) -> JSONResponse:
    """Execute the first agent found in a squad that matches a role pattern."""
    agent_role = payload.agent_role
    input = payload.input
    client_name = payload.client_name
    knowledge_base_path = payload.knowledge_base_path
    matching_agents = []

    for slug, agent_class in AGENT_REGISTRY.items():
        if (
            agent_class.squad == squad_name
            and _matches_role(agent_role, slug, agent_class.display_name)
        ):
            matching_agents.append((slug, agent_class))

    if not matching_agents:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No agents in squad '{squad_name}' match role '{agent_role}'",
        )

    # Use the first matching agent
    agent_slug, agent_class = matching_agents[0]
    try:
        agent_instance = agent_class(
            client_name=client_name,
            knowledge_base_path=knowledge_base_path,
        )
        result = agent_instance.primary_action(input)
    except FileNotFoundError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Knowledge base not found: {e}",
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Agent execution failed: {e}",
        )

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "squad": squad_name,
            "agent": agent_slug,
            "input": input,
            "result": result,
            "client": client_name,
            "matched_agents": len(matching_agents),
        },
    )
