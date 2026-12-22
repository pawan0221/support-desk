"""
src/services/stock_alert_service.py
--------------------------------------------------------------------------------
Background stock-return alert checker:
  - Scans Active StockSubscription records whose ProductCatalog item now has
    stock_qty > 0.
  - Sends an SMTP email alert if SMTP settings are configured in .env;
    otherwise (or if SMTP fails) saves a CustomerNotification so it appears
    directly in the customer's Support chat.
  - Never logs SMTP passwords or crashes the server/chat.
--------------------------------------------------------------------------------
"""

from __future__ import annotations

import logging
import random
import smtplib
import sys
import threading
from datetime import datetime
from email.message import EmailMessage

from src.database import (
    Customer,
    CustomerNotification,
    ProductCatalog,
    StockSubscription,
    get_db,
    write_audit_log,
)
from src.services.integration_utils import (
    execute_with_retry,
    read_int_env,
    read_integration_env,
)

logger = logging.getLogger("supportdesk-stock-alerts")
if not logger.handlers:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s [STOCK-ALERT] %(levelname)s: %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

_stop_event = threading.Event()
_worker_thread: threading.Thread | None = None


def _send_email_alert(to_email: str, subject: str, body: str) -> bool:
    host = read_integration_env("SMTP_HOST")
    user = read_integration_env("SMTP_USER")
    password = read_integration_env("SMTP_PASSWORD")
    sender = read_integration_env("SMTP_FROM")
    if not (host and user and password and sender and to_email):
        return False

    port = read_int_env("SMTP_PORT", 587, minimum=1, maximum=65535)

    def _deliver() -> bool:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = sender
        msg["To"] = to_email
        msg.set_content(body)
        with smtplib.SMTP(host, port, timeout=5) as server:
            server.starttls()
            server.login(user, password)
            server.send_message(msg)
        return True

    ok, _, err_msg = execute_with_retry(
        _deliver,
        max_retries=1,
        backoff_seconds=0.2,
        service_name="SMTP",
    )
    if not ok:
        logger.warning("SMTP stock alert failed (%s); falling back to in-chat notification", err_msg)
        return False
    return True


def check_and_dispatch_stock_alerts() -> list[dict]:
    """
    Find all Active back-in-stock subscriptions where the product is back in stock,
    notify customers via SMTP (if configured) or in-chat CustomerNotification, and
    mark each subscription Notified with an AuditLog entry.
    """
    dispatched: list[dict] = []

    with get_db() as session:
        active_subs = (
            session.query(StockSubscription)
            .filter(StockSubscription.status == "Active")
            .all()
        )
        if not active_subs:
            return []

        products_by_sku = {p.sku: p for p in session.query(ProductCatalog).all()}
        customers_by_id = {c.customer_id: c for c in session.query(Customer).all()}

        for sub in active_subs:
            product = products_by_sku.get(sub.sku)
            if not product or (product.stock_qty or 0) <= 0:
                continue

            customer = customers_by_id.get(sub.customer_id)
            message_text = (
                f"Back in stock: **{product.name}** (`{product.sku}`) is now available "
                f"({product.stock_qty} in stock at ${product.price:.2f})."
            )
            subject = f"SupportDesk Alert: {product.name} is back in stock"

            sent_email = False
            if customer and customer.email:
                sent_email = _send_email_alert(customer.email, subject, message_text)

            via = "email" if sent_email else "chat"
            if not sent_email:
                ntf_id = f"NTF-{random.randint(10000, 99999)}"
                session.add(CustomerNotification(
                    notification_id=ntf_id,
                    customer_id=sub.customer_id,
                    category="stock_alert",
                    message=message_text,
                    is_read=0,
                ))

            now = datetime.utcnow()
            sub.status = "Notified"
            sub.notified_via = via
            sub.notified_at = now

            write_audit_log(
                session,
                actor_username="stock_alert_worker",
                actor_role="system",
                customer_id=sub.customer_id,
                action="stock_alert_notified",
                target_type="stock_subscription",
                target_id=sub.subscription_id,
                details=f"SKU={product.sku}, Qty={product.stock_qty}, Via={via}",
            )
            logger.info(
                "Dispatched stock alert: sub=%s sku=%s customer=%s via=%s",
                sub.subscription_id,
                product.sku,
                sub.customer_id,
                via,
            )
            dispatched.append({
                "subscription_id": sub.subscription_id,
                "customer_id": sub.customer_id,
                "sku": product.sku,
                "product_name": product.name,
                "stock_qty": product.stock_qty,
                "notified_via": via,
            })

    return dispatched


def _worker_loop(interval_seconds: int) -> None:
    logger.info("Background stock alert worker started (interval=%ds)", interval_seconds)
    while not _stop_event.wait(interval_seconds):
        try:
            check_and_dispatch_stock_alerts()
        except Exception as exc:
            logger.warning("Stock alert worker error: %s", exc)
    logger.info("Background stock alert worker stopped")


def start_stock_alert_worker(interval_seconds: int = 60) -> None:
    global _worker_thread
    if _worker_thread is not None and _worker_thread.is_alive():
        return
    _stop_event.clear()
    _worker_thread = threading.Thread(
        target=_worker_loop,
        args=(max(5, int(interval_seconds)),),
        name="supportdesk-stock-alert-worker",
        daemon=True,
    )
    _worker_thread.start()


def stop_stock_alert_worker() -> None:
    _stop_event.set()
