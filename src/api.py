"""
src/api.py
--------------------------------------------------------------------------------
FastAPI Application Entrypoint
Clean modular architecture: mounts routers and manages lifespan.
--------------------------------------------------------------------------------
"""

from pathlib import Path
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from src.auth import get_optional_session
from src.services.agent_service import agent_service
from src.routers import (
    auth_router,
    health_router,
    chat_router,
    orders_router,
    tickets_router,
    upload_router,
    manager_router,
    invoices_router,
    returns_router,
    handoff_router,
    callbacks_router,
    sms_router,
    notifications_router,
)
from src.services.stock_alert_service import start_stock_alert_worker, stop_stock_alert_worker

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
LOGIN_UI_FILE_PATH = STATIC_DIR / "login.html"
UI_FILE_PATH = STATIC_DIR / "index.html"
MANAGER_UI_FILE_PATH = STATIC_DIR / "manager.html"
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
    start_stock_alert_worker(interval_seconds=60)
    yield
    stop_stock_alert_worker()
    agent_service.shutdown()


def create_application() -> FastAPI:
    """Factory function to construct the FastAPI application."""
    app = FastAPI(
        title="AI SupportDesk Multi-Agent API",
        description="Production-grade FastAPI architecture for LangGraph Support Desk with Guardrails and HITL",
        version="1.0.0",
        lifespan=lifespan
    )

    # Register Domain Routers
    app.include_router(auth_router)
    app.include_router(health_router)
    app.include_router(chat_router)
    app.include_router(orders_router)
    app.include_router(tickets_router)
    app.include_router(upload_router)
    app.include_router(manager_router)
    app.include_router(invoices_router)
    app.include_router(returns_router)
    app.include_router(handoff_router)
    app.include_router(callbacks_router)
    app.include_router(sms_router)
    app.include_router(notifications_router)

    # Static Assets (CSS & Uploaded Files)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")

    @app.get("/", include_in_schema=False)
    def root():
        """Redirects root path to the unified login page."""
        return RedirectResponse(url="/login", status_code=302)

    @app.get("/login", response_class=HTMLResponse, include_in_schema=False)
    def login_page():
        """Serves the unified two-role login page (Support & Manager)."""
        if LOGIN_UI_FILE_PATH.exists():
            return HTMLResponse(content=LOGIN_UI_FILE_PATH.read_text(encoding="utf-8"))
        return HTMLResponse(content="<h2>Login UI file not found in static/login.html</h2>")

    @app.get("/support", response_class=HTMLResponse, include_in_schema=False)
    def support_page(request: Request):
        """Serves the Support chat workspace when authenticated; otherwise redirects to /login."""
        session = get_optional_session(request)
        if session is None:
            return RedirectResponse(url="/login", status_code=302)
        if UI_FILE_PATH.exists():
            return HTMLResponse(content=UI_FILE_PATH.read_text(encoding="utf-8"))
        return HTMLResponse(content="<h2>UI file not found in static/index.html</h2>")

    @app.get("/manager", response_class=HTMLResponse, include_in_schema=False)
    def manager_page(request: Request):
        """Serves the Manager approval portal only to authenticated Managers."""
        session = get_optional_session(request)
        if session is None:
            return RedirectResponse(url="/login", status_code=302)
        if session.role != "manager":
            return HTMLResponse(
                content=(
                    "<!DOCTYPE html><html lang='en'><head><meta charset='UTF-8'>"
                    "<meta name='viewport' content='width=device-width, initial-scale=1.0'>"
                    "<title>Access Denied - SupportDesk</title>"
                    "<link rel='preconnect' href='https://fonts.googleapis.com'>"
                    "<link rel='preconnect' href='https://fonts.gstatic.com' crossorigin>"
                    "<link href='https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap' rel='stylesheet'>"
                    "<link rel='stylesheet' href='/static/styles.css'>"
                    "</head><body class='auth-page'>"
                    "<div class='card auth-card' style='text-align:center;'>"
                    "<div class='badge badge-red' style='margin:0 auto 12px;'>403 Forbidden</div>"
                    "<h2 style='margin-bottom:8px;'>Access Denied</h2>"
                    "<p class='muted' style='margin-bottom:20px;'>Manager role is required to open /manager.</p>"
                    "<div style='display:flex;gap:10px;justify-content:center;'>"
                    "<a href='/support' class='btn btn-secondary'>Back to Support Chat</a>"
                    "<a href='/login' class='btn btn-primary'>Switch Account</a>"
                    "</div></div></body></html>"
                ),
                status_code=403,
            )
        if MANAGER_UI_FILE_PATH.exists():
            return HTMLResponse(content=MANAGER_UI_FILE_PATH.read_text(encoding="utf-8"))
        return HTMLResponse(content="<h2>Manager UI file not found in static/manager.html</h2>")

    return app


app = create_application()
