from __future__ import annotations

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path

from ghostagency.api.routes import agents, squads, health, dashboard
from ghostagency.api.middleware.rate_limiter import get_client_identifier, rate_limiter
from ghostagency.core.config import API_PREFIX

# Paths that must never be throttled: the health probe and the dashboard assets.
UNTHROTTLED = (f"{API_PREFIX}/health", "/static", "/dashboard")


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(
        title="Ghost Agency API",
        description="REST API and Dashboard for Ghost Agency's AI agents",
        version="1.0.0",
        docs_url=f"{API_PREFIX}/docs",
        redoc_url=f"{API_PREFIX}/redoc",
    )

    @app.middleware("http")
    async def throttle(request: Request, call_next):
        """Per-key (license) or per-IP in-memory throttling.

        Runs before routing so a scripted client cannot hammer a 404 either.
        Returns 429 rather than raising: an HTTPException inside middleware is a 500.
        """
        if not request.url.path.startswith(UNTHROTTLED):
            try:
                await rate_limiter.check_rate_limit(request, get_client_identifier(request))
            except Exception:
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    content={"detail": "Rate limit exceeded"},
                )
        return await call_next(request)

    # CORS middleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],  # In production, restrict to specific origins
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Include API routers (under API_PREFIX)
    app.include_router(agents.router, prefix=API_PREFIX)
    app.include_router(squads.router, prefix=API_PREFIX)
    app.include_router(health.router, prefix=API_PREFIX)

    # Include dashboard routes (at root level)
    app.include_router(dashboard.router)

    # Mount static files
    static_dir = Path(__file__).parent.parent.parent / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
