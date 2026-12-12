import re
from io import BytesIO
from uuid import UUID
from xml.sax.saxutils import escape

from fastapi import APIRouter, HTTPException, Request
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import func
from starlette.concurrency import run_in_threadpool

from app.audit import record_audit_log
from app.dependencies import Repository
from app.models import Customer, CustomerFamilyMember, Sale
from app.report_data import SALE_STATES
from app.sales import Seller, sale_detail
from app.transactions import branch_document, branch_id_for, commit
from app.whatsapp_client import WhatsAppClient, WhatsAppDeliveryError, WhatsAppUnavailable
from app.whatsapp_settings import delivery_error, enabled_config

router = APIRouter(prefix="/api/v1/sales", tags=["WhatsApp invoices"])


def normal_number(phone):
    if not phone or not re.fullmatch(r"\+?[0-9() .-]+", phone.strip()):
        return None
    digits = re.sub(r"[^0-9]", "", phone)
    return digits if re.fullmatch(r"[1-9][0-9]{7,14}", digits) else None


def recipient_number(phone):
    return normal_number(phone) if phone and phone.strip().startswith("+") else None


async def patient_by_number(repo, digits):
    matches = list(await repo.session.scalars(repo.select(Customer).where(
        func.regexp_replace(Customer.phone, "[^0-9]", "", "g") == digits,
    ).limit(2)))
    if len(matches) > 1:
        raise HTTPException(409, "More than one patient matches this WhatsApp number")
    return matches[0] if matches else None


async def invoice_recipient(repo, sale):
    patient = await repo.get(Customer, sale.customer_id) if sale.customer_id else None
    if patient is None or not patient.whatsapp_opt_in:
        raise HTTPException(409, "The customer has not opted in to WhatsApp messages")
    digits = recipient_number(patient.phone)
    if sale.family_member_id is not None:
        member = await repo.get(CustomerFamilyMember, sale.family_member_id)
        if member is not None and member.customer_id == patient.id:
            family_digits = recipient_number(member.phone)
            if family_digits and family_digits != digits:
                contact = await patient_by_number(repo, family_digits)
                if contact is not None and contact.whatsapp_opt_in:
                    return family_digits
    if not digits:
        raise HTTPException(409, "Save the customer's international WhatsApp number with a leading +")
    return digits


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
        text(f"Issued {detail['created_at']:%d %b %Y}"),
        text(f"Customer: {(detail['customer'] or {}).get('name', '')}"),
        Spacer(1, 10),
    ]
    data = [["Medicine / batch", "Qty", "Rate (INR)", "GST (INR)", "Total (INR)"]]
    for row in detail["lines"]:
        data.append([text(f"{row['brand_name']} · {row['batch_no']}"), row["qty"],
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
        ("Total", "grand_total"), ("Paid", "paid_amount"), ("Due", "due_amount"),
    ):
        story.append(text(f"{label}: INR {detail[field]:.2f}"))
    SimpleDocTemplate(output, title=f"Invoice {detail['invoice_no']}").build(story)
    return output.getvalue()


async def deliver_invoice(repo, sale, config, settings, http):
    if sale.status not in SALE_STATES:
        raise HTTPException(409, "Complete the sale before sharing its invoice")
    recipient = await invoice_recipient(repo, sale)
    detail = await sale_detail(repo, sale)
    graph = WhatsAppClient(http, settings, config)
    filename = f"invoice-{sale.invoice_no}.pdf"
    pdf = await run_in_threadpool(invoice_pdf, detail)
    media = {"id": await graph.upload_pdf(filename, pdf), "filename": filename}
    if config.invoice_template:
        return await graph.template(recipient, config.invoice_template, config.template_language, components=[{
            "type": "header", "parameters": [{"type": "document", "document": media}],
        }])
    return await graph.message(recipient, "document", media)


@router.post("/{sale_id}/share-whatsapp")
async def share_invoice(sale_id: UUID, request: Request, actor: Seller, repo: Repository):
    branch = await branch_id_for(repo, actor)
    sale = await branch_document(repo, Sale, branch, sale_id)
    config = await enabled_config(repo)
    state = request.app.state
    try:
        message_id = await deliver_invoice(repo, sale, config, state.config, state.whatsapp_http)
    except (WhatsAppUnavailable, WhatsAppDeliveryError) as error:
        raise delivery_error(error) from error
    await record_audit_log(repo, request, user_id=actor.user_id, action="whatsapp.invoice_shared",
                           entity_type="sale", entity_id=sale.id)
    await commit(repo)
    return {"status": "accepted", "message_id": message_id}
