"""
src/api.py
--------------------------------------------------------------------------------
FastAPI Application Entrypoint
Clean modular architecture: mounts routers, registers CORS, and manages lifespan.
--------------------------------------------------------------------------------
"""

from pathlib import Path
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

from src.services.agent_service import agent_service
from src.routers import (
    health_router,
    chat_router,
    orders_router,
    tickets_router,
    upload_router,
)

UI_FILE_PATH = Path(__file__).resolve().parent.parent / "static" / "index.html"
UPLOAD_DIR = Path(__file__).resolve().parent.parent / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Application Lifespan:
      Initializes the LangGraph multi-agent application on server startup.
      Cleans up resources on shutdown.
    """
    agent_service.initialize()
    yield
    agent_service.shutdown()


def create_application() -> FastAPI:
    """Factory function to construct the FastAPI application."""
    app = FastAPI(
        title="AI SupportDesk Multi-Agent API",
        description="Production-grade FastAPI architecture for LangGraph Support Desk with Guardrails and HITL",
        version="1.0.0",
        lifespan=lifespan
    )

    # Cross-Origin Resource Sharing (CORS) Middleware
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Register Domain Routers
    app.include_router(health_router)
    app.include_router(chat_router)
    app.include_router(orders_router)
    app.include_router(tickets_router)
    app.include_router(upload_router)

    # Static Assets for Uploaded Files
    app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def root():
        """Serves the interactive web UI for testing agents."""
        if UI_FILE_PATH.exists():
            return HTMLResponse(content=UI_FILE_PATH.read_text(encoding="utf-8"))
        return HTMLResponse(content="<h2>UI file not found in static/index.html</h2>")

    return app


app = create_application()
