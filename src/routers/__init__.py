from src.routers.health import router as health_router
from src.routers.chat import router as chat_router
from src.routers.orders import router as orders_router
from src.routers.tickets import router as tickets_router
from src.routers.upload import router as upload_router

__all__ = ["health_router", "chat_router", "orders_router", "tickets_router", "upload_router"]

