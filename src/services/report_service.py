"""
src/services/report_service.py
--------------------------------------------------------------------------------
Manager Reports service supporting JSON previews (first 20 rows), Excel-safe
UTF-8 BOM CSV exports (with formula-injection protection), and paginated PDF
exports via ReportLab. All database queries use SQLAlchemy parameterized binds.
--------------------------------------------------------------------------------
"""

import csv
import io
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas as pdf_canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import func

from src.database import RefundRecord, SupportTicket, get_db

MAX_EXPORT_ROWS = 5000
PREVIEW_ROW_LIMIT = 20

VALID_REPORT_TYPES = {"refunds", "tickets"}
VALID_FORMATS = {"json", "csv", "pdf"}
VALID_REFUND_STATUSES = {"all", "approved", "auto_approved", "rejected", "pending_approval"}
VALID_TICKET_STATUSES = {"all", "open", "resolved"}
VALID_PRIORITIES = {"all", "Low", "Medium", "High", "Urgent"}

REFUND_COLUMNS = [
    "Refund ID",
    "Order ID",
    "Amount",
    "Status",
    "Decision",
    "Reason",
    "Created Date",
]

TICKET_COLUMNS = [
    "Ticket ID",
    "Order ID",
    "Category",
    "Priority",
    "Status",
    "Summary",
    "Created Date",
]


@dataclass
class ReportFilters:
    report_type: str
    from_date: str | None
    to_date: str | None
    start_dt: datetime | None
    end_exclusive_dt: datetime | None
    status: str
    priority: str
    fmt: str


class NumberedCanvas(pdf_canvas.Canvas):
    """Canvas subclass that writes 'Page X of Y' in the footer."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_page_number(total_pages)
            super().showPage()
        super().save()

    def _draw_page_number(self, page_count: int):
        self.saveState()
        self.setFont("Helvetica", 8)
        self.setFillColor(colors.HexColor("#64748b"))
        page_text = f"Page {self._pageNumber} of {page_count}"
        self.drawRightString(self._pagesize[0] - 0.5 * inch, 0.35 * inch, page_text)
        self.restoreState()


def sanitize_csv_cell(value: Any) -> str:
    """
    Neutralize spreadsheet formula injection:
    Prefix a single quote if a text value starts with =, +, -, or @.
    """
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if text.startswith(("=", "+", "-", "@")) or text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _parse_date(date_str: str | None, field_name: str) -> tuple[str | None, datetime | None]:
    clean = (date_str or "").strip()
    if not clean:
        return None, None
    try:
        parsed = datetime.strptime(clean, "%Y-%m-%d")
        return clean, parsed
    except ValueError:
        raise ValueError(f"Invalid '{field_name}' date '{clean}'. Expected YYYY-MM-DD.")


def validate_report_filters(
    report_type: str,
    from_date: str | None = None,
    to_date: str | None = None,
    status: str | None = None,
    priority: str | None = None,
    fmt: str = "json",
) -> ReportFilters:
    """Validate all report query parameters strictly."""
    clean_type = (report_type or "").strip().lower()
    if clean_type not in VALID_REPORT_TYPES:
        raise ValueError("Invalid report type. Must be 'refunds' or 'tickets'.")

    clean_fmt = (fmt or "json").strip().lower()
    if clean_fmt not in VALID_FORMATS:
        raise ValueError("Invalid format. Must be 'json', 'csv', or 'pdf'.")

    from_str, start_dt = _parse_date(from_date, "from")
    to_str, to_dt = _parse_date(to_date, "to")
    if start_dt and to_dt and start_dt > to_dt:
        raise ValueError("'from' date cannot be after 'to' date.")
    end_exclusive_dt = (to_dt + timedelta(days=1)) if to_dt else None

    clean_status = (status or "all").strip().lower() or "all"
    if clean_type == "refunds":
        if clean_status not in VALID_REFUND_STATUSES:
            raise ValueError(
                f"Invalid status '{status}' for refunds. Allowed: {sorted(VALID_REFUND_STATUSES)}"
            )
    else:
        if clean_status not in VALID_TICKET_STATUSES:
            raise ValueError(
                f"Invalid status '{status}' for tickets. Allowed: {sorted(VALID_TICKET_STATUSES)}"
            )

    raw_priority = (priority or "all").strip() or "all"
    if clean_type == "tickets":
        priority_map = {p.lower(): p for p in VALID_PRIORITIES}
        if raw_priority.lower() not in priority_map:
            raise ValueError(
                f"Invalid priority '{priority}' for tickets. Allowed: {sorted(VALID_PRIORITIES)}"
            )
        clean_priority = priority_map[raw_priority.lower()]
    else:
        if raw_priority.lower() != "all":
            raise ValueError("Priority filter is only supported for tickets reports.")
        clean_priority = "all"

    return ReportFilters(
        report_type=clean_type,
        from_date=from_str,
        to_date=to_str,
        start_dt=start_dt,
        end_exclusive_dt=end_exclusive_dt,
        status=clean_status,
        priority=clean_priority,
        fmt=clean_fmt,
    )


def _query_refunds_report(filters: ReportFilters) -> dict[str, Any]:
    with get_db() as session:
        base_q = session.query(RefundRecord)
        if filters.start_dt is not None:
            base_q = base_q.filter(RefundRecord.created_at >= filters.start_dt)
        if filters.end_exclusive_dt is not None:
            base_q = base_q.filter(RefundRecord.created_at < filters.end_exclusive_dt)
        if filters.status != "all":
            base_q = base_q.filter(RefundRecord.status == filters.status)

        total_count = base_q.count()
        total_amount = float(
            base_q.with_entities(func.coalesce(func.sum(RefundRecord.amount), 0.0)).scalar() or 0.0
        )
        approved_count = base_q.filter(RefundRecord.status.in_(["approved", "auto_approved"])).count()
        rejected_count = base_q.filter(RefundRecord.status == "rejected").count()

        records = (
            base_q.order_by(RefundRecord.created_at.desc(), RefundRecord.id.desc())
            .limit(MAX_EXPORT_ROWS)
            .all()
        )

        rows: list[list[Any]] = []
        for rec in records:
            rows.append([
                rec.refund_id,
                rec.order_id,
                f"{rec.amount:.2f}" if rec.amount is not None else "0.00",
                rec.status or "",
                rec.manager_decision or "",
                rec.reason or "",
                rec.created_at.strftime("%Y-%m-%d %H:%M") if rec.created_at else "",
            ])

    return {
        "title": "Refunds Report",
        "columns": REFUND_COLUMNS,
        "rows": rows,
        "total_count": total_count,
        "truncated": total_count > MAX_EXPORT_ROWS,
        "summary": {
            "total_refunds": total_count,
            "total_amount": round(total_amount, 2),
            "approved": approved_count,
            "rejected": rejected_count,
        },
    }


def _query_tickets_report(filters: ReportFilters) -> dict[str, Any]:
    with get_db() as session:
        base_q = session.query(SupportTicket)
        if filters.start_dt is not None:
            base_q = base_q.filter(SupportTicket.created_at >= filters.start_dt)
        if filters.end_exclusive_dt is not None:
            base_q = base_q.filter(SupportTicket.created_at < filters.end_exclusive_dt)
        if filters.status == "resolved":
            base_q = base_q.filter(SupportTicket.status.ilike("Resolved%"))
        elif filters.status == "open":
            base_q = base_q.filter(~SupportTicket.status.ilike("Resolved%"))
        if filters.priority != "all":
            base_q = base_q.filter(SupportTicket.priority == filters.priority)

        total_count = base_q.count()
        resolved_count = base_q.filter(SupportTicket.status.ilike("Resolved%")).count()
        open_count = total_count - resolved_count

        records = (
            base_q.order_by(SupportTicket.created_at.desc(), SupportTicket.id.desc())
            .limit(MAX_EXPORT_ROWS)
            .all()
        )

        rows: list[list[Any]] = []
        for t in records:
            rows.append([
                t.ticket_id,
                t.order_id or "",
                t.category or "",
                t.priority or "",
                t.status or "",
                t.summary or "",
                t.created_at.strftime("%Y-%m-%d %H:%M") if t.created_at else "",
            ])

    return {
        "title": "Tickets Report",
        "columns": TICKET_COLUMNS,
        "rows": rows,
        "total_count": total_count,
        "truncated": total_count > MAX_EXPORT_ROWS,
        "summary": {
            "total": total_count,
            "open": open_count,
            "resolved": resolved_count,
        },
    }


def generate_report_data(filters: ReportFilters) -> dict[str, Any]:
    if filters.report_type == "refunds":
        return _query_refunds_report(filters)
    return _query_tickets_report(filters)


def render_csv_bytes(report_data: dict[str, Any]) -> bytes:
    """Render report rows as UTF-8 with BOM CSV with formula-injection protection."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(report_data["columns"])
    for row in report_data["rows"]:
        writer.writerow([sanitize_csv_cell(cell) for cell in row])
    if report_data["truncated"]:
        writer.writerow([
            f"NOTE: Output truncated at {MAX_EXPORT_ROWS} rows "
            f"(total matching rows: {report_data['total_count']})."
        ])
    return buf.getvalue().encode("utf-8-sig")


def _format_filter_summary(filters: ReportFilters) -> str:
    parts = [
        f"From: {filters.from_date or 'Any'}",
        f"To: {filters.to_date or 'Any'}",
        f"Status: {filters.status}",
    ]
    if filters.report_type == "tickets":
        parts.append(f"Priority: {filters.priority}")
    return " | ".join(parts)


def render_pdf_bytes(report_data: dict[str, Any], filters: ReportFilters) -> bytes:
    """Render report as a paginated landscape PDF using ReportLab."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(letter),
        leftMargin=0.45 * inch,
        rightMargin=0.45 * inch,
        topMargin=0.5 * inch,
        bottomMargin=0.55 * inch,
        title=report_data["title"],
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=16,
        textColor=colors.HexColor("#0f172a"),
        spaceAfter=4,
    )
    meta_style = ParagraphStyle(
        "ReportMeta",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        textColor=colors.HexColor("#475569"),
        spaceAfter=3,
    )
    warn_style = ParagraphStyle(
        "ReportWarn",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=9,
        textColor=colors.HexColor("#b45309"),
        spaceAfter=8,
    )
    header_cell_style = ParagraphStyle(
        "HeaderCell",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8.5,
        textColor=colors.white,
        leading=11,
    )
    body_cell_style = ParagraphStyle(
        "BodyCell",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        textColor=colors.HexColor("#0f172a"),
        leading=10.5,
        wordWrap="CJK",
    )

    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    elements = [
        Paragraph(xml_escape(f"SupportDesk - {report_data['title']}"), title_style),
        Paragraph(xml_escape(f"Generated: {generated_at}"), meta_style),
        Paragraph(xml_escape(f"Filters: {_format_filter_summary(filters)}"), meta_style),
        Spacer(1, 8),
    ]

    # Summary bar table
    summary = report_data["summary"]
    if filters.report_type == "refunds":
        summary_headers = ["Total Refunds", "Total Amount", "Approved", "Rejected"]
        summary_vals = [
            str(summary["total_refunds"]),
            f"${summary['total_amount']:.2f}",
            str(summary["approved"]),
            str(summary["rejected"]),
        ]
    else:
        summary_headers = ["Total Tickets", "Open", "Resolved"]
        summary_vals = [
            str(summary["total"]),
            str(summary["open"]),
            str(summary["resolved"]),
        ]

    summary_table = Table(
        [summary_headers, summary_vals],
        colWidths=[(doc.width / len(summary_headers))] * len(summary_headers),
    )
    summary_table.setStyle(
        TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eff6ff")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#1d4ed8")),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, 0), 8.5),
            ("BACKGROUND", (0, 1), (-1, 1), colors.white),
            ("TEXTCOLOR", (0, 1), (-1, 1), colors.HexColor("#0f172a")),
            ("FONTNAME", (0, 1), (-1, 1), "Helvetica-Bold"),
            ("FONTSIZE", (0, 1), (-1, 1), 11),
            ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor("#cbd5e1")),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#e2e8f0")),
            ("ALIGN", (0, 0), (-1, -1), "LEFT"),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ])
    )
    elements.append(summary_table)
    elements.append(Spacer(1, 10))

    if report_data["truncated"]:
        elements.append(
            Paragraph(
                xml_escape(
                    f"Notice: Report truncated to the first {MAX_EXPORT_ROWS} rows "
                    f"out of {report_data['total_count']} matching records."
                ),
                warn_style,
            )
        )

    if not report_data["rows"]:
        elements.append(Paragraph("No records matched the selected filters.", meta_style))
    else:
        if filters.report_type == "refunds":
            col_widths = [
                0.95 * inch,
                0.85 * inch,
                0.75 * inch,
                1.10 * inch,
                0.95 * inch,
                4.25 * inch,
                1.25 * inch,
            ]
        else:
            col_widths = [
                0.90 * inch,
                0.80 * inch,
                1.45 * inch,
                0.75 * inch,
                1.45 * inch,
                3.50 * inch,
                1.25 * inch,
            ]

        table_rows = [
            [Paragraph(xml_escape(col), header_cell_style) for col in report_data["columns"]]
        ]
        for row in report_data["rows"]:
            table_rows.append(
                [Paragraph(xml_escape(str(cell or "")), body_cell_style) for cell in row]
            )

        data_table = Table(table_rows, colWidths=col_widths, repeatRows=1)
        data_table.setStyle(
            TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2563eb")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                ("BOX", (0, 0), (-1, -1), 0.75, colors.HexColor("#cbd5e1")),
                ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ])
        )
        elements.append(data_table)

    doc.build(elements, canvasmaker=NumberedCanvas)
    return buf.getvalue()


def build_report_filename(report_type: str, fmt: str) -> str:
    today_str = datetime.now().strftime("%Y-%m-%d")
    return f"{report_type}_{today_str}.{fmt}"
