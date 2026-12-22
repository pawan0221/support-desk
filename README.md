# AI SupportDesk Multi-Agent System

Enterprise-style customer support desk built with **FastAPI**, **LangGraph**, **Model Context Protocol (MCP)**, **SQLAlchemy** (SQLite locally or PostgreSQL), and a responsive Light/Dark SaaS web UI.

---

## Architecture Overview

| Service | Default Address | Responsibility |
| --- | --- | --- |
| **FastAPI Web App** | `http://127.0.0.1:8000` | Serves `/login`, `/support`, `/manager`, REST APIs, owner-only PDF invoices/labels, Reports CSV/PDF, and background stock-alert worker |
| **Customer MCP Server** | `http://127.0.0.1:8001/mcp` | Exposes customer-only tools over Streamable HTTP (private network). Requires `X-Internal-Secret` + session-injected `X-Customer-Id` |
| **Manager MCP Server** | `http://127.0.0.1:8002/mcp` | Separate strictly read-only MCP server for Manager Copilot. Requires `X-Internal-Secret` + `X-Actor-Role: manager` |

### Key Security & Design Rules
- **`customer_id` is never a tool parameter.** The server derives it strictly from the signed `HttpOnly`, `SameSite=Strict` session cookie (`supportdesk_session`) and injects it into MCP HTTP headers.
- **Customer isolation:** Customers can only read or modify their own orders, returns, labels, invoices, callbacks, SMS updates, and notifications.
- **Manager isolation:** Customer agents and the Customer MCP server (`8001`) expose **zero** manager tools.
- **Confirmation before writes:** Data-changing tools require `confirmed=False` preview first, then explicit customer confirmation (`confirmed=True`).
- **Deterministic Python rules:** Refund limits (`< $50` auto-approve, `>= $50` or damaged requires manager sign-off), return window (`30` days), warranty dates, office hours (`09:00–18:00 UTC`), goodwill coupon caps (`$20`), and risk scores are enforced in Python — never by the AI.
- **Privacy-safe audit log:** Write actions are recorded in `AuditLog` (`audit_logs`) with masked phone numbers (`***-***-6543`). Passwords, API tokens, and raw phone numbers are never logged.

---

## Customer MCP Tools (`127.0.0.1:8001/mcp`)

### Order & Return Tools
| Tool | Confirm? | What It Needs / Rules |
| --- | --- | --- |
| `lookup_order(order_id)` | No | Owned order details, items, shipping address, tracking |
| `track_shipment(tracking_number)` | No | Carrier status & ETA for an owned shipment |
| `get_delivery_estimate(order_id)` | No | Expected delivery window from status & carrier data |
| `check_refund_status(order_id)` | No | Refund status for an owned order |
| `cancel_order(order_id, confirmed)` | Yes | Uses `evaluate_order_eligibility`; `Processing` orders only |
| `update_shipping_address(order_id, street, city, state, postal_code, country, confirmed)` | Yes | Uses `evaluate_order_eligibility`; validates address fields; `Processing` only |
| `get_invoice(order_id)` | No | Itemized breakdown + owner-only PDF link (`GET /api/invoices/{order_id}.pdf`) |
| `start_return(order_id, reason, confirmed)` | Yes | Uses `evaluate_order_eligibility`; `Delivered`, within 30 days, not already returned/refunded |
| `reorder_item(order_id, confirmed)` | Yes | Creates a new `Processing` order copying items from a past owned order |
| `apply_goodwill_coupon(order_id, reason, requested_amount, confirmed)` | Yes | Delay/complaint required, max 1 per order; `<= $20` auto-applied, `> $20` creates manager approval ticket |
| `check_order_eligibility(order_id)` | No | Single Python rule check for `can_return`, `can_cancel`, `can_change_address` with reasons |
| `check_warranty(order_id, item_name)` | No | Delivery date + product warranty months (`0` for consumables); exact end date |
| `get_return_label(order_id, reason, confirmed)` | Yes | Creates/reuses `RET-...`, advances stage to `label_created`, returns owner-only PDF (`GET /api/returns/{return_code}/label.pdf`) |
| `track_return(return_code_or_order_id)` | No | Shows 5-stage return timeline (`requested` → `label_created` → `picked_up` → `received` → `refunded`) |
| `report_missing_item(order_id, item_name, notes, confirmed)` | Yes | `Delivered` only; validates item exists in order; files `High`-priority `Missing Item Claim` ticket queued for `/manager` |

### Product Tools
| Tool | Confirm? | What It Needs / Rules |
| --- | --- | --- |
| `product_info(product_query)` | No | Size, price, warranty, description, stock by SKU or name |
| `compare_products(product_a, product_b)` | No | Side-by-side comparison returned as a safe Markdown table in chat |
| `check_stock(product_query)` | No | Availability count and expected restock date (or unknown) |
| `subscribe_back_in_stock(product_query, confirmed)` | Yes | Out-of-stock products only; rate-limited; background worker notifies via SMTP (if configured) or in-chat (`GET /api/notifications`) |

### Help, Policy & Notification Tools
| Tool | Confirm? | What It Needs / Rules |
| --- | --- | --- |
| `search_policy(query)` | No | Searches store policy guidance |
| `get_faq_answer(question)` | No | Answers from `/faq/*.md`; says `"I don't know"` and offers a ticket if unmatched |
| `schedule_callback(date, time_slot, phone_number, topic, order_id, timezone, confirmed)` | Yes | `YYYY-MM-DD` (today to +30 days), `09:00–18:00`, global slot-conflict check with suggestions, masked phone, optional Google Calendar (`mock` default), rate-limited (`5/hr`), visible in `/manager` **Callbacks** tab |
| `send_order_sms_update(order_id, phone_number, update_type, confirmed)` | Yes | `order_status` / `delivery_update` / `opt_in` / `refund_update`; masked phone, optional Twilio (`mock` default), rate-limited (`5/hr`) |
| `translate_message(text, target_language)` | No | Translates replies (including Hindi) while locking IDs, `$` amounts, dates, times, and PDF links verbatim; internal rules remain in English |
| `create_support_ticket(summary, priority, category, order_id, image_url)` | No | Creates ticket with SLA `due_at` and ownership check if `order_id` given |
| `lookup_ticket(ticket_id)` | No | Looks up ticket status scoped to owner |
| `escalate_to_human(summary, order_id, confirmed)` | Yes | Hands chat to `/support` **Handoff Queue** (`GET /api/handoffs`) |

---

## Manager Read-Only MCP Tools (`127.0.0.1:8002/mcp`)

Accessible **only** via `POST /api/manager/copilot` with a signed Manager session:

| Tool | Purpose |
| --- | --- |
| `list_pending_refunds()` | Lists paused chat refunds, pending DB refunds, open damaged/missing tickets, and pending goodwill coupons with Python risk scores |
| `get_customer_history(customer_id)` | Privacy-safe summary (masked email, orders, refunds, tickets, returns; no passwords/payment/street addresses) |
| `get_refund_stats()` | Pending, approved, auto-approved, rejected, approval rate, approved dollar total, open/overdue ticket counts |
| `get_risky_refunds(min_risk)` | Filters refunds/tickets scored `Low` / `Medium` / `High` using fixed Python rules |
| `find_overdue_tickets()` | Open tickets past SLA `due_at` |

---

## `.env` Configuration Reference

Copy `.env.example` to `.env` and fill in your values. Never commit `.env`.

| Variable | Required? | Default / Notes |
| --- | --- | --- |
| `OPENAI_API_KEY`, `OPENAI_MODEL`, `OPENAI_BASE_URL` | Yes | LLM provider credentials (e.g., Groq OpenAI-compatible endpoint) |
| `DATABASE_URL` | Yes | SQLite (`sqlite:///./servicedesk.db`) or PostgreSQL DSN |
| `SUPPORT_USERNAME`, `SUPPORT_PASSWORD` | Yes | Credentials for the Support role login tab |
| `MANAGER_USERNAME`, `MANAGER_PASSWORD` | Yes | Credentials for the Manager role login tab |
| `SESSION_SECRET` | Yes | Strong secret used for HMAC-SHA256 cookies & internal MCP header auth |
| `MCP_SERVER_URL` | Optional | `http://127.0.0.1:8001/mcp` |
| `CALENDAR_PROVIDER` | Optional | `mock` (auto-uses Google Calendar if both Google vars below are set and mode is unset) |
| `GOOGLE_CALENDAR_ID`, `GOOGLE_CALENDAR_ACCESS_TOKEN` | Optional | Google Calendar API v3 event creation for `schedule_callback` |
| `CALENDAR_TIMEOUT_SECONDS`, `CALENDAR_MAX_RETRIES` | Optional | `5` seconds / `2` retries |
| `SMS_PROVIDER` | Optional | `mock` (set `twilio` to enable real SMS) |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER` | Optional | Required only when `SMS_PROVIDER=twilio` |
| `SMS_TIMEOUT_SECONDS`, `SMS_MAX_RETRIES` | Optional | `5` seconds / `2` retries |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | Optional | Email delivery for back-in-stock alerts (falls back to in-chat alerts if unset) |

---

## Sample Seeded Data (`init_database.py`)

- **Customers:** `CUST-501` (Alice — default Support session), `CUST-502` (Bob), `CUST-503` (Charlie)
- **Orders (`CUST-501`):** `ORD-101` (Delivered, 24m keyboard warranty), `ORD-104` (Processing), `ORD-105` (Delivered 5d ago, return-eligible), `ORD-106` (In Transit - Delayed), `ORD-107` (Delivered >30d ago), `ORD-108` (Warranty expired), `ORD-109` (`RET-20001` `picked_up`), `ORD-110` (`RET-20002` `refunded`), `ORD-112` (Multi-item for missing-item claims)
- **Other Customers' Data (for access-denial tests):** `ORD-102` / `ORD-111` / `RET-20003` (`CUST-502`), `ORD-103` (`CUST-503`)
- **Products:** `PROD-KB01`..`PROD-LS08` (out-of-stock: `PROD-HP02`, `PROD-SSD04` with restock date; `PROD-HUB07` unknown restock date)

---

## Running Locally (Windows PowerShell)

```powershell
# 1. Initialize database & seed sample orders, returns, and products
.venv\Scripts\python.exe init_database.py

# 2. Terminal 1 — Customer MCP server (127.0.0.1:8001)
.venv\Scripts\python.exe mcp_server.py

# 3. Terminal 2 — Manager Read-Only MCP server (127.0.0.1:8002)
.venv\Scripts\python.exe manager_mcp_server.py

# 4. Terminal 3 — FastAPI Web App (127.0.0.1:8000)
.venv\Scripts\python.exe -m uvicorn src.api:app --host 127.0.0.1 --port 8000
```

Open:
- **Login:** http://127.0.0.1:8000/login
- **Support Workspace:** http://127.0.0.1:8000/support
- **Manager Portal:** http://127.0.0.1:8000/manager
- **API Docs:** http://127.0.0.1:8000/docs

### Running Automated Tests

```powershell
.venv\Scripts\python.exe tests\test_12tools_phase4_full.py
.venv\Scripts\python.exe tests\test_12tools_phase1.py
.venv\Scripts\python.exe tests\test_12tools_phase2.py
.venv\Scripts\python.exe tests\test_12tools_phase3.py
.venv\Scripts\python.exe tests\test_phase1_customer_tools.py
.venv\Scripts\python.exe tests\test_phase2_manager_tools.py
.venv\Scripts\python.exe tests\test_part1_callbacks.py
.venv\Scripts\python.exe tests\test_part2_sms.py
.venv\Scripts\python.exe tests\test_role_login.py
.venv\Scripts\python.exe tests\test_reports.py
```
