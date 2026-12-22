"""
src/routers/invoices.py
--------------------------------------------------------------------------------
Owner-verified PDF invoice download endpoint.
--------------------------------------------------------------------------------
"""

from fastapi import APIRouter, Depends, HTTPException, Response, status

from src.auth import SessionUser, require_authenticated
from src.database import Customer, Order, ReturnRequest, get_db
from src.tools.customer_tools import (
    compute_invoice_breakdown,
    render_invoice_pdf,
    render_return_label_pdf,
)

router = APIRouter(prefix="/api/invoices", tags=["Invoices"])
returns_router = APIRouter(prefix="/api/returns", tags=["Returns"])


@router.get("/{order_id}.pdf")
def download_invoice_pdf(order_id: str, user: SessionUser = Depends(require_authenticated)):
    """Download an itemized invoice PDF only if the order belongs to the session customer."""
    clean_id = (order_id or "").strip().upper()
    with get_db() as session:
        order = session.query(Order).filter(Order.order_id == clean_id).first()
        if not order:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Order '{clean_id}' was not found.",
            )

        if user.role != "manager" and order.customer_id != user.customer_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: invoice for order '{clean_id}' does not belong to your account.",
            )

        customer = session.query(Customer).filter(Customer.customer_id == order.customer_id).first()
        invoice_data = compute_invoice_breakdown(order, customer)
        pdf_bytes = render_invoice_pdf(invoice_data)

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="invoice_{clean_id}.pdf"'},
    )


@returns_router.get("/{return_code}/label.pdf")
def download_return_label_pdf(return_code: str, user: SessionUser = Depends(require_authenticated)):
    """Download a printable return shipping label PDF only for the return's owner (or manager)."""
    clean_code = (return_code or "").strip().upper()
    with get_db() as session:
        ret = session.query(ReturnRequest).filter(ReturnRequest.return_code == clean_code).first()
        if not ret:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Return '{clean_code}' was not found.",
            )

        if user.role != "manager" and ret.customer_id != user.customer_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: return label '{clean_code}' does not belong to your account.",
            )

        order = session.query(Order).filter(Order.order_id == ret.order_id).first()
        if not order:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Order '{ret.order_id}' for return '{clean_code}' was not found.",
            )

        customer = session.query(Customer).filter(Customer.customer_id == order.customer_id).first()
        pdf_bytes = render_return_label_pdf(ret, order, customer)

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="return_label_{clean_code}.pdf"'},
    )
