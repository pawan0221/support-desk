"""
src/database.py
--------------------------------------------------------------------------------
CORE CONCEPT: Enterprise Database Connection (PostgreSQL with SQLAlchemy)

Instead of temporary mock dictionaries, real enterprise multi-agent systems
connect to persistent relational databases.

This module provides:
  1. SQLAlchemy Engine & Session connection pool.
  2. Declarative ORM models: Customer, Order, SupportTicket, RefundRecord.
  3. Context-managed session helper `get_db()`.
  4. `init_db()` function to automatically create tables and seed baseline records.
--------------------------------------------------------------------------------
"""

import os
import json
from datetime import datetime
from contextlib import contextmanager
from dotenv import load_dotenv

from sqlalchemy import (
    create_engine,
    Column,
    Integer,
    String,
    Float,
    DateTime,
    Text,
)
from sqlalchemy.orm import declarative_base, sessionmaker

load_dotenv()

# Fetch DATABASE_URL from .env or default to local Docker Postgres
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg2://postgres:postgres@localhost:5432/servicedesk"
)

# Initialize SQLAlchemy engine
if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False},
    )
else:
    engine = create_engine(
        DATABASE_URL,
        pool_pre_ping=True,  # Automatically verify connections before using
        pool_size=5,
        max_overflow=10
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


# --- ORM MODELS ---

class Customer(Base):
    __tablename__ = "customers"
    
    id = Column(Integer, primary_key=True, index=True)
    customer_id = Column(String(50), unique=True, index=True, nullable=False)
    name = Column(String(100), nullable=False)
    email = Column(String(100), nullable=False)


class Order(Base):
    __tablename__ = "orders"
    
    id = Column(Integer, primary_key=True, index=True)
    order_id = Column(String(50), unique=True, index=True, nullable=False)
    customer_id = Column(String(50), index=True, nullable=False)
    status = Column(String(50), nullable=False)  # "Delivered", "In Transit", "Processing"
    items = Column(Text, nullable=False)         # JSON list of item strings
    total_amount = Column(Float, nullable=False)
    delivery_date = Column(String(50), nullable=False)
    tracking_number = Column(String(50), index=True, nullable=False)
    carrier = Column(String(50), nullable=False)  # "FedEx", "UPS", "USPS"
    shipping_address = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        items_list = []
        if self.items:
            try:
                parsed = json.loads(self.items)
                items_list = parsed if isinstance(parsed, list) else [str(parsed)]
            except Exception:
                # Fallback for plain text or malformed JSON strings
                clean_str = self.items.strip("[]'\"{}")
                items_list = [clean_str] if clean_str else [self.items]
                
        return {
            "order_id": self.order_id,
            "customer_id": self.customer_id,
            "status": self.status,
            "items": items_list,
            "total_amount": self.total_amount,
            "delivery_date": self.delivery_date,
            "tracking_number": self.tracking_number,
            "carrier": self.carrier,
            "shipping_address": self.shipping_address,
        }


class SupportTicket(Base):
    __tablename__ = "support_tickets"
    
    id = Column(Integer, primary_key=True, index=True)
    ticket_id = Column(String(50), unique=True, index=True, nullable=False)
    customer_id = Column(String(50), index=True, nullable=True)
    order_id = Column(String(50), index=True, nullable=True)
    image_url = Column(Text, nullable=True)
    summary = Column(Text, nullable=False)
    priority = Column(String(20), default="Medium")  # "Low", "Medium", "High", "Urgent"
    category = Column(String(50), default="General")
    status = Column(String(50), default="Open - Queued for Tier 2 Support")
    sla_hours = Column(Integer, default=48)
    due_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "ticket_id": self.ticket_id,
            "customer_id": self.customer_id,
            "order_id": self.order_id,
            "image_url": self.image_url,
            "summary": self.summary,
            "priority": self.priority,
            "category": self.category,
            "status": self.status,
            "sla_hours": self.sla_hours,
            "due_at": self.due_at.isoformat() if self.due_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    actor_username = Column(String(100), nullable=False)
    actor_role = Column(String(50), nullable=False)
    customer_id = Column(String(50), index=True, nullable=True)
    action = Column(String(100), index=True, nullable=False)
    target_type = Column(String(50), nullable=False)
    target_id = Column(String(100), index=True, nullable=False)
    details = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class ReturnRequest(Base):
    __tablename__ = "return_requests"

    id = Column(Integer, primary_key=True, index=True)
    return_code = Column(String(50), unique=True, index=True, nullable=False)
    order_id = Column(String(50), unique=True, index=True, nullable=False)
    customer_id = Column(String(50), index=True, nullable=False)
    reason = Column(Text, nullable=False)
    status = Column(String(50), default="Approved - Return Label Issued", nullable=False)
    # Return lifecycle stage: requested -> label_created -> picked_up -> received -> refunded
    stage = Column(String(30), default="requested", nullable=True)
    label_created_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class CouponRecord(Base):
    __tablename__ = "coupon_records"

    id = Column(Integer, primary_key=True, index=True)
    coupon_code = Column(String(50), unique=True, index=True, nullable=False)
    order_id = Column(String(50), index=True, nullable=False)
    customer_id = Column(String(50), index=True, nullable=False)
    amount = Column(Float, nullable=False)
    reason = Column(Text, nullable=False)
    status = Column(String(50), nullable=False)  # "Applied", "Pending Manager Approval", "Approved", "Rejected"
    manager_decision = Column(String(50), nullable=True)
    manager_feedback = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    decided_at = Column(DateTime, nullable=True)


class HandoffRequest(Base):
    __tablename__ = "handoff_requests"

    id = Column(Integer, primary_key=True, index=True)
    handoff_id = Column(String(50), unique=True, index=True, nullable=False)
    thread_id = Column(String(100), index=True, nullable=True)
    customer_id = Column(String(50), index=True, nullable=False)
    summary = Column(Text, nullable=False)
    status = Column(String(50), default="Open", nullable=False)  # "Open", "Joined", "Resolved"
    assigned_to = Column(String(100), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)


class CallbackBooking(Base):
    __tablename__ = "callback_bookings"

    id = Column(Integer, primary_key=True, index=True)
    booking_id = Column(String(50), unique=True, index=True, nullable=False)
    customer_id = Column(String(50), index=True, nullable=False)
    order_id = Column(String(50), index=True, nullable=True)
    phone_masked = Column(String(40), nullable=False)
    scheduled_for = Column(String(32), index=True, nullable=False)  # "YYYY-MM-DD HH:MM"
    timezone = Column(String(40), default="UTC", nullable=False)
    topic = Column(Text, nullable=False)
    provider = Column(String(30), default="mock", nullable=False)  # "mock" | "google_calendar" | "fallback"
    calendar_event_id = Column(String(120), nullable=True)
    calendar_link = Column(Text, nullable=True)
    status = Column(String(40), default="Scheduled", nullable=False)  # "Scheduled" | "Fallback - Queued" | "Cancelled"
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "booking_id": self.booking_id,
            "customer_id": self.customer_id,
            "order_id": self.order_id,
            "phone_masked": self.phone_masked,
            "scheduled_for": self.scheduled_for,
            "timezone": self.timezone,
            "topic": self.topic,
            "provider": self.provider,
            "calendar_event_id": self.calendar_event_id,
            "calendar_link": self.calendar_link,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class SmsNotification(Base):
    __tablename__ = "sms_notifications"

    id = Column(Integer, primary_key=True, index=True)
    sms_id = Column(String(50), unique=True, index=True, nullable=False)
    customer_id = Column(String(50), index=True, nullable=False)
    order_id = Column(String(50), index=True, nullable=True)
    phone_masked = Column(String(40), nullable=False)
    event_type = Column(String(40), default="order_status", nullable=False)
    message_preview = Column(Text, nullable=False)
    provider = Column(String(30), default="mock", nullable=False)  # "mock" | "twilio" | "fallback"
    provider_message_id = Column(String(120), nullable=True)
    status = Column(String(40), default="Sent", nullable=False)  # "Sent" | "Fallback - Queued"
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "sms_id": self.sms_id,
            "customer_id": self.customer_id,
            "order_id": self.order_id,
            "phone_masked": self.phone_masked,
            "event_type": self.event_type,
            "message_preview": self.message_preview,
            "provider": self.provider,
            "provider_message_id": self.provider_message_id,
            "status": self.status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class ProductCatalog(Base):
    __tablename__ = "product_catalog"

    id = Column(Integer, primary_key=True, index=True)
    sku = Column(String(40), unique=True, index=True, nullable=False)
    name = Column(String(120), index=True, nullable=False)
    category = Column(String(60), nullable=False)
    price = Column(Float, nullable=False)
    size = Column(String(80), nullable=False)
    description = Column(Text, nullable=False)
    warranty_months = Column(Integer, default=12, nullable=False)
    stock_qty = Column(Integer, default=0, nullable=False)
    restock_date = Column(String(40), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "sku": self.sku,
            "name": self.name,
            "category": self.category,
            "price": self.price,
            "size": self.size,
            "description": self.description,
            "warranty_months": self.warranty_months,
            "stock_qty": self.stock_qty,
            "in_stock": (self.stock_qty or 0) > 0,
            "restock_date": self.restock_date,
        }


class StockSubscription(Base):
    __tablename__ = "stock_subscriptions"

    id = Column(Integer, primary_key=True, index=True)
    subscription_id = Column(String(50), unique=True, index=True, nullable=False)
    customer_id = Column(String(50), index=True, nullable=False)
    sku = Column(String(40), index=True, nullable=False)
    product_name = Column(String(120), nullable=False)
    status = Column(String(30), default="Active", nullable=False)  # "Active" | "Notified" | "Cancelled"
    notified_via = Column(String(20), nullable=True)  # "email" | "chat"
    notified_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "subscription_id": self.subscription_id,
            "customer_id": self.customer_id,
            "sku": self.sku,
            "product_name": self.product_name,
            "status": self.status,
            "notified_via": self.notified_via,
            "notified_at": self.notified_at.isoformat() if self.notified_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


class CustomerNotification(Base):
    __tablename__ = "customer_notifications"

    id = Column(Integer, primary_key=True, index=True)
    notification_id = Column(String(50), unique=True, index=True, nullable=False)
    customer_id = Column(String(50), index=True, nullable=False)
    category = Column(String(40), default="stock_alert", nullable=False)
    message = Column(Text, nullable=False)
    is_read = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    def to_dict(self):
        return {
            "notification_id": self.notification_id,
            "customer_id": self.customer_id,
            "category": self.category,
            "message": self.message,
            "is_read": bool(self.is_read),
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


def write_audit_log(
    session,
    *,
    actor_username: str,
    actor_role: str,
    customer_id: str | None,
    action: str,
    target_type: str,
    target_id: str,
    details: str = "",
) -> AuditLog:
    """Persist an audit log entry inside the active SQLAlchemy session."""
    entry = AuditLog(
        actor_username=actor_username or "system",
        actor_role=actor_role or "system",
        customer_id=customer_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        details=details,
    )
    session.add(entry)
    return entry


class RefundRecord(Base):
    __tablename__ = "refund_records"
    
    id = Column(Integer, primary_key=True, index=True)
    refund_id = Column(String(50), unique=True, index=True, nullable=False)
    order_id = Column(String(50), index=True, nullable=False)
    amount = Column(Float, nullable=False)
    reason = Column(Text, nullable=True)
    status = Column(String(50), nullable=False)  # "auto_approved", "approved", "rejected", "pending_approval"
    manager_decision = Column(String(20), nullable=True)
    manager_feedback = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


@contextmanager
def get_db():
    """
    Context manager providing a safe transactional database session.
    Automatically commits on success or rolls back on exception.
    """
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db():
    """
    Creates all database tables and seeds initial production-like test data
    if tables are currently empty.
    """
    Base.metadata.create_all(bind=engine)
    
    with get_db() as session:
        # Ensure schema migrations are applied to existing tables
        from datetime import timedelta
        from sqlalchemy import text
        if DATABASE_URL.startswith("sqlite"):
            for stmt in (
                "ALTER TABLE orders ADD COLUMN shipping_address TEXT",
                "ALTER TABLE support_tickets ADD COLUMN due_at DATETIME",
                "ALTER TABLE return_requests ADD COLUMN stage VARCHAR(30) DEFAULT 'requested'",
                "ALTER TABLE return_requests ADD COLUMN label_created_at DATETIME",
                "ALTER TABLE return_requests ADD COLUMN updated_at DATETIME",
            ):
                try:
                    session.execute(text(stmt))
                except Exception:
                    pass
        else:
            try:
                session.execute(text("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS order_id VARCHAR(50);"))
                session.execute(text("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS image_url TEXT;"))
                session.execute(text("ALTER TABLE orders ADD COLUMN IF NOT EXISTS shipping_address TEXT;"))
                session.execute(text("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS due_at TIMESTAMP;"))
                session.execute(text("ALTER TABLE return_requests ADD COLUMN IF NOT EXISTS stage VARCHAR(30) DEFAULT 'requested';"))
                session.execute(text("ALTER TABLE return_requests ADD COLUMN IF NOT EXISTS label_created_at TIMESTAMP;"))
                session.execute(text("ALTER TABLE return_requests ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP;"))
            except Exception:
                pass
            
        # Seed sample orders individually if missing so new test orders are added safely
        recent_delivery = (datetime.utcnow() - timedelta(days=5)).strftime("%Y-%m-%d")

        def days_ago(n: int) -> str:
            return (datetime.utcnow() - timedelta(days=n)).strftime("%Y-%m-%d")

        sample_orders = [
            Order(
                order_id="ORD-101",
                customer_id="CUST-501",
                status="Delivered",
                items=json.dumps(["Ergonomic Mechanical Keyboard", "USB-C Braided Cable"]),
                total_amount=129.99,
                delivery_date="2026-10-20",
                tracking_number="TRK-98765",
                carrier="FedEx",
                shipping_address="123 Oak St, Austin, TX 78701, USA",
            ),
            Order(
                order_id="ORD-102",
                customer_id="CUST-502",
                status="In Transit",
                items=json.dumps(["Noise Cancelling Wireless Headphones"]),
                total_amount=249.50,
                delivery_date="2026-10-30 (Estimated)",
                tracking_number="TRK-54321",
                carrier="UPS",
                shipping_address="456 Pine Ave, Seattle, WA 98101, USA",
            ),
            Order(
                order_id="ORD-103",
                customer_id="CUST-503",
                status="Delivered",
                items=json.dumps(["Microfiber Cleaning Cloth (3-pack)"]),
                total_amount=15.00,
                delivery_date="2026-10-25",
                tracking_number="TRK-11223",
                carrier="USPS",
                shipping_address="789 Maple Rd, Denver, CO 80202, USA",
            ),
            Order(
                order_id="ORD-104",
                customer_id="CUST-501",
                status="Processing",
                items=json.dumps(["Smart Desk Lamp", "Surge Protector Strip"]),
                total_amount=64.99,
                delivery_date="Pending Shipment",
                tracking_number="PENDING",
                carrier="FedEx",
                shipping_address="123 Oak St, Austin, TX 78701, USA",
            ),
            Order(
                order_id="ORD-105",
                customer_id="CUST-501",
                status="Delivered",
                items=json.dumps(["Wireless Presenter Remote", "AA Batteries (4-pack)"]),
                total_amount=39.99,
                delivery_date=recent_delivery,
                tracking_number="TRK-44556",
                carrier="FedEx",
                shipping_address="123 Oak St, Austin, TX 78701, USA",
            ),
            Order(
                order_id="ORD-106",
                customer_id="CUST-501",
                status="In Transit - Delayed",
                items=json.dumps(["4K USB-C Webcam"]),
                total_amount=89.00,
                delivery_date="2026-12-22 (Delayed)",
                tracking_number="TRK-77889",
                carrier="UPS",
                shipping_address="123 Oak St, Austin, TX 78701, USA",
            ),
            Order(
                order_id="ORD-107",
                customer_id="CUST-501",
                status="Delivered",
                items=json.dumps(["Aluminum Laptop Stand"]),
                total_amount=49.00,
                delivery_date="2026-09-01",
                tracking_number="TRK-99001",
                carrier="USPS",
                shipping_address="123 Oak St, Austin, TX 78701, USA",
            ),
            # Warranty expired + return window expired
            Order(
                order_id="ORD-108",
                customer_id="CUST-501",
                status="Delivered",
                items=json.dumps(["Wireless Bluetooth Mouse"]),
                total_amount=29.99,
                delivery_date="2025-06-01",
                tracking_number="TRK-10808",
                carrier="USPS",
                shipping_address="123 Oak St, Austin, TX 78701, USA",
            ),
            # Return already picked up by carrier (seeded RET-20001)
            Order(
                order_id="ORD-109",
                customer_id="CUST-501",
                status="Delivered",
                items=json.dumps(["Portable SSD 1TB"]),
                total_amount=119.00,
                delivery_date=days_ago(10),
                tracking_number="TRK-10909",
                carrier="FedEx",
                shipping_address="123 Oak St, Austin, TX 78701, USA",
            ),
            # Return fully refunded (seeded RET-20002)
            Order(
                order_id="ORD-110",
                customer_id="CUST-501",
                status="Delivered",
                items=json.dumps(["Mechanical Keycap Set"]),
                total_amount=45.00,
                delivery_date=days_ago(20),
                tracking_number="TRK-11010",
                carrier="UPS",
                shipping_address="123 Oak St, Austin, TX 78701, USA",
            ),
            # Another customer's return with a label (seeded RET-20003) for ownership tests
            Order(
                order_id="ORD-111",
                customer_id="CUST-502",
                status="Delivered",
                items=json.dumps(["Gaming Headset Stand"]),
                total_amount=34.00,
                delivery_date=days_ago(3),
                tracking_number="TRK-11111",
                carrier="UPS",
                shipping_address="456 Pine Ave, Seattle, WA 98101, USA",
            ),
            # Multi-item package for missing-item claims
            Order(
                order_id="ORD-112",
                customer_id="CUST-501",
                status="Delivered",
                items=json.dumps(["USB-C Hub 7-in-1", "HDMI Cable 2m", "Laptop Sleeve 14in"]),
                total_amount=79.00,
                delivery_date=days_ago(2),
                tracking_number="TRK-11212",
                carrier="FedEx",
                shipping_address="123 Oak St, Austin, TX 78701, USA",
            ),
        ]
        default_addresses = {o.order_id: o.shipping_address for o in sample_orders}
        existing_orders = {row.order_id: row for row in session.query(Order).all()}
        for sample_order in sample_orders:
            existing = existing_orders.get(sample_order.order_id)
            if not existing:
                session.add(sample_order)
            elif not existing.shipping_address:
                existing.shipping_address = default_addresses.get(sample_order.order_id)
        session.flush()

        # Seed sample returns at different lifecycle stages (for track_return tests)
        sample_returns = [
            ("RET-20001", "ORD-109", "CUST-501", "Drive is slower than advertised", "picked_up"),
            ("RET-20002", "ORD-110", "CUST-501", "Wrong keycap profile", "refunded"),
            ("RET-20003", "ORD-111", "CUST-502", "No longer needed", "label_created"),
        ]
        existing_return_codes = {r[0] for r in session.query(ReturnRequest.return_code).all()}
        for code, oid, cid, reason, stage in sample_returns:
            if code not in existing_return_codes:
                session.add(ReturnRequest(
                    return_code=code,
                    order_id=oid,
                    customer_id=cid,
                    reason=reason,
                    status="Approved - Return Label Issued",
                    stage=stage,
                    label_created_at=datetime.utcnow() - timedelta(days=2),
                    updated_at=datetime.utcnow() - timedelta(days=1),
                    created_at=datetime.utcnow() - timedelta(days=3),
                ))
        # Backfill stage for older return rows created before stages existed
        for legacy in session.query(ReturnRequest).filter(ReturnRequest.stage.is_(None)).all():
            legacy.stage = "requested"
            
        if session.query(Customer).count() == 0:
            sample_customers = [
                Customer(customer_id="CUST-501", name="Alice Johnson", email="alice@example.com"),
                Customer(customer_id="CUST-502", name="Bob Smith", email="bob@example.com"),
                Customer(customer_id="CUST-503", name="Charlie Brown", email="charlie@example.com"),
            ]
            session.add_all(sample_customers)

        # Seed product catalog individually if missing
        restock_soon = (datetime.utcnow() + timedelta(days=7)).strftime("%Y-%m-%d")
        restock_later = (datetime.utcnow() + timedelta(days=14)).strftime("%Y-%m-%d")
        sample_products = [
            ProductCatalog(
                sku="PROD-KB01",
                name="Ergonomic Mechanical Keyboard",
                category="Peripherals",
                price=119.99,
                size="36 x 13 x 3.5 cm (TKL, 87 keys)",
                description="Split ergonomic mechanical keyboard with tactile quiet switches and USB-C braided cable.",
                warranty_months=24,
                stock_qty=18,
                restock_date=None,
            ),
            ProductCatalog(
                sku="PROD-HP02",
                name="Noise Cancelling Wireless Headphones",
                category="Audio",
                price=249.50,
                size="19 x 16 x 8 cm (260g over-ear)",
                description="Active noise cancelling Bluetooth 5.3 headphones with 35-hour battery and travel case.",
                warranty_months=12,
                stock_qty=0,
                restock_date=restock_soon,
            ),
            ProductCatalog(
                sku="PROD-WC03",
                name="4K USB-C Webcam",
                category="Video",
                price=89.00,
                size="10 x 4.5 x 4 cm (clip mount)",
                description="Ultra HD 4K webcam with dual beamforming microphones, privacy shutter, and auto light correction.",
                warranty_months=12,
                stock_qty=12,
                restock_date=None,
            ),
            ProductCatalog(
                sku="PROD-SSD04",
                name="Portable SSD 1TB",
                category="Storage",
                price=119.00,
                size="8.5 x 5.2 x 0.9 cm (58g pocket)",
                description="Rugged NVMe external SSD with up to 1050 MB/s read/write over USB 3.2 Gen 2.",
                warranty_months=36,
                stock_qty=0,
                restock_date=restock_later,
            ),
            ProductCatalog(
                sku="PROD-MS05",
                name="Wireless Bluetooth Mouse",
                category="Peripherals",
                price=29.99,
                size="11.2 x 6.3 x 3.8 cm (85g compact)",
                description="Silent-click ergonomic wireless mouse with adjustable 800-3200 DPI and multi-device pairing.",
                warranty_months=12,
                stock_qty=34,
                restock_date=None,
            ),
            ProductCatalog(
                sku="PROD-LP06",
                name="Smart Desk Lamp",
                category="Lighting",
                price=49.99,
                size="42 x 15 x 15 cm (adjustable arm)",
                description="Dimmable LED desk lamp with 5 color temperatures, auto-brightness sensor, and USB charging port.",
                warranty_months=12,
                stock_qty=9,
                restock_date=None,
            ),
            ProductCatalog(
                sku="PROD-HUB07",
                name="USB-C Hub 7-in-1",
                category="Accessories",
                price=44.99,
                size="12 x 3.5 x 1.2 cm (aluminum)",
                description="Compact aluminum USB-C hub with 4K HDMI, 3x USB-A 3.0, SD/microSD readers, and 100W PD pass-through.",
                warranty_months=12,
                stock_qty=0,
                restock_date=None,
            ),
            ProductCatalog(
                sku="PROD-LS08",
                name="Aluminum Laptop Stand",
                category="Ergonomics",
                price=49.00,
                size="25 x 22 x 14 cm (fits 11-16 in)",
                description="Anodized aluminum riser with non-slip silicone pads and ventilated cooling design.",
                warranty_months=12,
                stock_qty=22,
                restock_date=None,
            ),
        ]
        existing_skus = {row[0] for row in session.query(ProductCatalog.sku).all()}
        for prod in sample_products:
            if prod.sku not in existing_skus:
                session.add(prod)
            
    backend_name = "SQLite" if DATABASE_URL.startswith("sqlite") else "PostgreSQL"
    print(f"[OK] {backend_name} Database initialized and seeded successfully.")
