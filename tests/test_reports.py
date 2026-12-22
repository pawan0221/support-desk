"""
tests/test_reports.py
--------------------------------------------------------------------------------
End-to-end verification for Manager Reports:
  1. Access control: /api/manager/reports/{type} refuses logged-out (401)
     and Support users (403) with "Access denied".
  2. Filter validation rejects invalid type, date, range, status, and priority.
  3. Refunds CSV & PDF downloads (UTF-8 BOM, headers, filename, valid PDF bytes).
  4. Tickets CSV & PDF downloads (UTF-8 BOM, headers, filename, valid PDF bytes).
  5. Empty date range returns 0 rows cleanly across JSON, CSV, and PDF.
  6. CSV formula-injection protection escapes '=1+1' as "'=1+1".
  7. /manager page contains the new Reports section and export buttons.
--------------------------------------------------------------------------------
"""

import csv
import io
import sys
import uuid
from datetime import datetime
from pathlib import Path

import httpx
from dotenv import dotenv_values

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.database import SupportTicket, get_db

API_BASE_URL = "http://127.0.0.1:8000"


def main():
    env = dotenv_values(ROOT_DIR / ".env")
    sup_user = env.get("SUPPORT_USERNAME", "")
    sup_pass = env.get("SUPPORT_PASSWORD", "")
    mgr_user = env.get("MANAGER_USERNAME", "")
    mgr_pass = env.get("MANAGER_PASSWORD", "")
    assert sup_user and sup_pass and mgr_user and mgr_pass

    today_str = datetime.now().strftime("%Y-%m-%d")
    formula_ticket_id = f"TICK-{uuid.uuid4().hex[:4].upper()}"

    client = httpx.Client(base_url=API_BASE_URL, timeout=30.0, follow_redirects=False)

    try:
        print("\n[1/7] Testing report URL with NO login and as SUPPORT...")
        for rtype in ("refunds", "tickets"):
            r_unauth = client.get(f"/api/manager/reports/{rtype}")
            assert r_unauth.status_code == 401 and "access denied" in r_unauth.json()["detail"].lower(), (
                r_unauth.status_code,
                r_unauth.text,
            )

        r_sup_login = client.post(
            "/api/auth/login",
            json={"role": "support", "username": sup_user, "password": sup_pass},
        )
        assert r_sup_login.status_code == 200, r_sup_login.text

        for rtype in ("refunds", "tickets"):
            r_sup = client.get(f"/api/manager/reports/{rtype}")
            assert r_sup.status_code == 403 and "access denied" in r_sup.json()["detail"].lower(), (
                r_sup.status_code,
                r_sup.text,
            )
        print("  OK: Logged-out (401) and Support (403) both received 'Access denied'.")

        print("\n[2/7] Logging in as Manager & checking /manager Reports UI...")
        client.post("/api/auth/logout")
        r_mgr_login = client.post(
            "/api/auth/login",
            json={"role": "manager", "username": mgr_user, "password": mgr_pass},
        )
        assert r_mgr_login.status_code == 200, r_mgr_login.text

        r_mgr_html = client.get("/manager")
        assert r_mgr_html.status_code == 200
        assert "navReports" in r_mgr_html.text
        assert "Download CSV" in r_mgr_html.text and "Download PDF" in r_mgr_html.text
        assert "/api/manager/reports/" in r_mgr_html.text
        print("  OK: /manager serves the Reports sidebar tab, filters, and export buttons.")

        print("\n[3/7] Testing strict filter validation...")
        bad_queries = [
            "/api/manager/reports/orders",
            "/api/manager/reports/refunds?from=not-a-date",
            "/api/manager/reports/refunds?from=2026-12-20&to=2026-12-01",
            "/api/manager/reports/refunds?status=bogus",
            "/api/manager/reports/refunds?priority=High",
            "/api/manager/reports/tickets?priority=Critical",
            "/api/manager/reports/refunds?format=xlsx",
        ]
        for path in bad_queries:
            r_bad = client.get(path)
            assert r_bad.status_code == 400, (path, r_bad.status_code, r_bad.text)
        print(f"  OK: All {len(bad_queries)} invalid filter queries rejected with 400.")

        print("\n[4/7] Downloading Refunds JSON, CSV, and PDF...")
        r_ref_json = client.get("/api/manager/reports/refunds?format=json")
        assert r_ref_json.status_code == 200, r_ref_json.text
        d_ref = r_ref_json.json()
        assert len(d_ref["rows"]) <= 20
        assert set(d_ref["summary"].keys()) == {"total_refunds", "total_amount", "approved", "rejected"}

        r_ref_csv = client.get("/api/manager/reports/refunds?format=csv")
        assert r_ref_csv.status_code == 200
        assert r_ref_csv.content.startswith(b"\xef\xbb\xbf"), "Missing UTF-8 BOM"
        assert f"refunds_{today_str}.csv" in r_ref_csv.headers.get("content-disposition", "")
        ref_csv_rows = list(csv.reader(io.StringIO(r_ref_csv.content.decode("utf-8-sig"))))
        assert ref_csv_rows[0] == ["Refund ID", "Order ID", "Amount", "Status", "Decision", "Reason", "Created Date"]

        r_ref_pdf = client.get("/api/manager/reports/refunds?format=pdf")
        assert r_ref_pdf.status_code == 200
        assert r_ref_pdf.content.startswith(b"%PDF-"), "Invalid PDF header"
        assert f"refunds_{today_str}.pdf" in r_ref_pdf.headers.get("content-disposition", "")
        print(
            f"  OK: Refunds -> {d_ref['total_count']} rows, CSV ({len(r_ref_csv.content)} bytes), "
            f"PDF ({len(r_ref_pdf.content)} bytes)"
        )

        print("\n[5/7] Downloading Tickets JSON, CSV, and PDF...")
        r_tkt_json = client.get("/api/manager/reports/tickets?format=json")
        assert r_tkt_json.status_code == 200, r_tkt_json.text
        d_tkt = r_tkt_json.json()
        assert len(d_tkt["rows"]) <= 20
        assert set(d_tkt["summary"].keys()) == {"total", "open", "resolved"}

        r_tkt_csv = client.get("/api/manager/reports/tickets?format=csv")
        assert r_tkt_csv.status_code == 200
        assert r_tkt_csv.content.startswith(b"\xef\xbb\xbf"), "Missing UTF-8 BOM"
        assert f"tickets_{today_str}.csv" in r_tkt_csv.headers.get("content-disposition", "")
        tkt_csv_rows = list(csv.reader(io.StringIO(r_tkt_csv.content.decode("utf-8-sig"))))
        assert tkt_csv_rows[0] == ["Ticket ID", "Order ID", "Category", "Priority", "Status", "Summary", "Created Date"]

        r_tkt_pdf = client.get("/api/manager/reports/tickets?format=pdf")
        assert r_tkt_pdf.status_code == 200
        assert r_tkt_pdf.content.startswith(b"%PDF-")
        assert f"tickets_{today_str}.pdf" in r_tkt_pdf.headers.get("content-disposition", "")
        print(
            f"  OK: Tickets -> {d_tkt['total_count']} rows, CSV ({len(r_tkt_csv.content)} bytes), "
            f"PDF ({len(r_tkt_pdf.content)} bytes)"
        )

        print("\n[6/7] Testing empty date range (from=2020-01-01&to=2020-01-02)...")
        for rtype in ("refunds", "tickets"):
            r_empty_json = client.get(f"/api/manager/reports/{rtype}?from=2020-01-01&to=2020-01-02&format=json")
            assert r_empty_json.status_code == 200
            assert r_empty_json.json()["total_count"] == 0 and r_empty_json.json()["rows"] == []

            r_empty_csv = client.get(f"/api/manager/reports/{rtype}?from=2020-01-01&to=2020-01-02&format=csv")
            assert r_empty_csv.status_code == 200 and r_empty_csv.content.startswith(b"\xef\xbb\xbf")

            r_empty_pdf = client.get(f"/api/manager/reports/{rtype}?from=2020-01-01&to=2020-01-02&format=pdf")
            assert r_empty_pdf.status_code == 200 and r_empty_pdf.content.startswith(b"%PDF-")
        print("  OK: Empty date range handled cleanly across JSON, CSV, and PDF.")

        print("\n[7/7] Testing CSV formula-injection protection with '=1+1' summary...")
        with get_db() as session:
            session.add(
                SupportTicket(
                    ticket_id=formula_ticket_id,
                    order_id="ORD-101",
                    summary="=1+1",
                    priority="Low",
                    category="Formula Test",
                    status="Open - Queued for Human Review",
                    sla_hours=48,
                )
            )

        r_inj_csv = client.get("/api/manager/reports/tickets?format=csv")
        assert r_inj_csv.status_code == 200
        parsed_rows = list(csv.reader(io.StringIO(r_inj_csv.content.decode("utf-8-sig"))))
        matched = [row for row in parsed_rows if row and row[0] == formula_ticket_id]
        assert len(matched) == 1, parsed_rows
        assert matched[0][5] == "'=1+1", f"Expected escaped \"'=1+1\", got {matched[0][5]!r}"
        print(f"  OK: Ticket {formula_ticket_id} summary '=1+1' exported safely as {matched[0][5]!r}.")

        print("\nALL MANAGER REPORTS TESTS PASSED!")
    finally:
        with get_db() as session:
            session.query(SupportTicket).filter(
                SupportTicket.ticket_id == formula_ticket_id
            ).delete(synchronize_session=False)


if __name__ == "__main__":
    main()
