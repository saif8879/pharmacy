from io import BytesIO
from uuid import UUID
from xml.sax.saxutils import escape

from fastapi import APIRouter, HTTPException, Request
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.audit import record_audit_log
from app.dependencies import Repository
from app.models import Sale
from app.report_data import SALE_STATES
from app.sales import Seller
from app.transactions import branch_document, lock_branch, commit
from app.wa_core import sale_event

router = APIRouter(prefix="/api/v1/sales", tags=["WhatsApp invoices"])


def invoice_pdf(detail) -> bytes:
    output = BytesIO()
    styles = getSampleStyleSheet()
    seller = detail["seller"]
    def text(value):
        return Paragraph(escape(str(value or "")), styles["BodyText"])

    story = [
        Paragraph(escape(seller["name"]), styles["Title"]),
        text(seller["branch_name"]),
        text(seller["branch_address"] or seller["address"]),
        text(f"GSTIN {seller['gst_number']}" if seller["gst_number"] else ""),
        Spacer(1, 10),
        Paragraph(escape(f"Invoice {detail['invoice_no']}"), styles["Heading2"]),
        text(f"Issued {detail['created_at']:%d %b %Y, %H:%M}"),
        text(f"Customer: {(detail['customer'] or {}).get('name', '')}"),
        Spacer(1, 10),
    ]
    data = [["Item / service", "Qty", "Rate (INR)", "GST (INR)", "Total (INR)"]]
    for row in detail["lines"]:
        description = (row["brand_name"] or "Item") + (" · " + row["batch_no"] if row["batch_no"] else "")
        if row.get("returned_qty"):
            description += f" (returned {row['returned_qty']})"
        data.append([text(description), row["qty"],
                     f"{row['unit_price']:.2f}", f"{row['tax_amount']:.2f}", f"{row['line_total']:.2f}"])
    table = Table(data, repeatRows=1, colWidths=[195, 32, 62, 62, 68])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#075E54")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#ECFDF5")]),
    ]))
    story.extend([table, Spacer(1, 10)])
    for label, field in (
        ("Subtotal", "subtotal"), ("Discount", "discount_total"), ("GST", "tax_total"),
        ("Invoice total", "grand_total"),
    ):
        story.append(text(f"{label}: INR {detail[field]:.2f}"))
    net = detail["paid_amount"] + detail["due_amount"]
    if detail["grand_total"] != net:
        story.append(text(f"Returns: INR {detail['grand_total'] - net:.2f}"))
        story.append(text(f"Net invoice amount: INR {net:.2f}"))
    story.extend([text(f"Paid: INR {detail['paid_amount']:.2f}"), text(f"Due: INR {detail['due_amount']:.2f}")])
    SimpleDocTemplate(output, title=f"Invoice {detail['invoice_no']}").build(story)
    return output.getvalue()


@router.post("/{sale_id}/share-whatsapp", status_code=202)
async def share_invoice(sale_id: UUID, request: Request, actor: Seller, repo: Repository):
    branch = await lock_branch(repo, actor)
    sale = await branch_document(repo, Sale, branch, sale_id)
    if sale.status not in SALE_STATES:
        raise HTTPException(409, "Complete the sale first")
    result = await sale_event(repo, sale, request.app.state.config)
    if not result:
        raise HTTPException(409, "Already queued, or missing consent, verification or an approved receipt notice")
    await record_audit_log(repo, request, user_id=actor.user_id, action="whatsapp.receipt_queued",
                           entity_type="sale", entity_id=sale.id)
    await commit(repo)
    return {"status": "queued", "id": result}
