from src.routers.auth import router as auth_router
from src.routers.health import router as health_router
from src.routers.chat import router as chat_router
from src.routers.orders import router as orders_router
from src.routers.tickets import router as tickets_router
from src.routers.upload import router as upload_router
from src.routers.manager import router as manager_router
from src.routers.invoices import router as invoices_router, returns_router
from src.routers.handoff import (
    router as handoff_router,
    callbacks_router,
    sms_router,
    notifications_router,
)

__all__ = [
    "auth_router",
    "health_router",
    "chat_router",
    "orders_router",
    "tickets_router",
    "upload_router",
    "manager_router",
    "invoices_router",
    "returns_router",
    "handoff_router",
    "callbacks_router",
    "sms_router",
    "notifications_router",
]

