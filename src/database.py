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
            "created_at": self.created_at.isoformat() if self.created_at else None
        }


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
        try:
            from sqlalchemy import text
            session.execute(text("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS order_id VARCHAR(50);"))
            session.execute(text("ALTER TABLE support_tickets ADD COLUMN IF NOT EXISTS image_url TEXT;"))
        except Exception:
            pass
            
        # Check if orders table is already populated
        if session.query(Order).count() == 0:
            sample_orders = [
                Order(
                    order_id="ORD-101",
                    customer_id="CUST-501",
                    status="Delivered",
                    items=json.dumps(["Ergonomic Mechanical Keyboard", "USB-C Braided Cable"]),
                    total_amount=129.99,
                    delivery_date="2026-10-20",
                    tracking_number="TRK-98765",
                    carrier="FedEx"
                ),
                Order(
                    order_id="ORD-102",
                    customer_id="CUST-502",
                    status="In Transit",
                    items=json.dumps(["Noise Cancelling Wireless Headphones"]),
                    total_amount=249.50,
                    delivery_date="2026-10-30 (Estimated)",
                    tracking_number="TRK-54321",
                    carrier="UPS"
                ),
                Order(
                    order_id="ORD-103",
                    customer_id="CUST-503",
                    status="Delivered",
                    items=json.dumps(["Microfiber Cleaning Cloth (3-pack)"]),
                    total_amount=15.00,
                    delivery_date="2026-10-25",
                    tracking_number="TRK-11223",
                    carrier="USPS"
                ),
            ]
            session.add_all(sample_orders)
            
        if session.query(Customer).count() == 0:
            sample_customers = [
                Customer(customer_id="CUST-501", name="Alice Johnson", email="alice@example.com"),
                Customer(customer_id="CUST-502", name="Bob Smith", email="bob@example.com"),
                Customer(customer_id="CUST-503", name="Charlie Brown", email="charlie@example.com"),
            ]
            session.add_all(sample_customers)
            
    print("[OK] PostgreSQL Database initialized and seeded successfully.")
