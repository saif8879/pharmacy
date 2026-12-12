import re
from datetime import date
from decimal import Decimal
from typing import Literal
from uuid import UUID
from xml.etree.ElementTree import Element, SubElement, tostring

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, text

from app.dependencies import Context, Repository, require_feature
from app.models import Customer, LedgerEntry, Purchase, Sale, Supplier
from app.reports import attachment, reporting_scope, session_rows, stream_csv

router = APIRouter(prefix="/api/v1/exports", tags=["exports"])
COLUMNS = (
    "row_type", "voucher_type", "voucher_id", "date", "branch_id", "invoice_no", "party_type", "party_id",
    "party_name", "taxable_amount", "gst_total", "grand_total", "paid", "due", "debit", "credit", "balance",
)
INVALID_XML = re.compile(r"[^\u0009\u000a\u000d\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def vouchers(scope, voucher_type):
    sale = voucher_type == "Sales"
    model = Sale if sale else Purchase
    party_model = Customer if sale else Supplier
    party_id = Sale.customer_id if sale else Purchase.supplier_id
    parties = scope.repo.select(party_model).with_only_columns(party_model.id, party_model.name).subquery()
    if sale:
        query, posted_at = scope.sales()
        day = scope.day(posted_at)
    else:
        query, day = scope.purchases(), Purchase.invoice_date
    return query.outerjoin(parties, parties.c.id == party_id).with_only_columns(
        model.id.label("voucher_id"), day.label("date"), model.branch_id, model.invoice_no,
        party_id.label("party_id"), func.coalesce(parties.c.name, "Cash").label("party_name"),
        (model.subtotal - model.discount_total).label("taxable_amount"), model.tax_total.label("gst_total"),
        model.grand_total, model.paid_amount.label("paid"), model.due_amount.label("due"),
    ).order_by(day, model.id)


def ledger_summary(scope, party_type):
    model = Customer if party_type == "customer" else Supplier
    parties = scope.repo.select(model).with_only_columns(model.id, model.name).subquery()
    debit = func.sum(LedgerEntry.debit)
    credit = func.sum(LedgerEntry.credit)
    balance = debit - credit if party_type == "customer" else credit - debit
    return scope.period(
        scope.by_branch(LedgerEntry).where(LedgerEntry.party_type == party_type),
        LedgerEntry.entry_date, timestamp=True,
    ).join(parties, parties.c.id == LedgerEntry.party_id).with_only_columns(
        LedgerEntry.branch_id, LedgerEntry.party_id, parties.c.name.label("party_name"),
        debit.label("debit"), credit.label("credit"), balance.label("balance"),
    ).group_by(LedgerEntry.branch_id, LedgerEntry.party_id, parties.c.name).order_by(
        LedgerEntry.branch_id, parties.c.name, LedgerEntry.party_id,
    )


async def tally_rows(request, scope):
    async with request.app.state.sessions() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        for kind, party in (("Sales", "customer"), ("Purchase", "supplier")):
            gst = Decimal(0)
            async for row in session_rows(session, vouchers(scope, kind)):
                values = {"row_type": "voucher", "voucher_type": kind, "party_type": party, **row._mapping}
                gst += values["gst_total"]
                yield [values.get(column) for column in COLUMNS]
            summary = {"row_type": "gst_total", "voucher_type": kind, "gst_total": gst}
            yield [summary.get(column) for column in COLUMNS]
            async for row in session_rows(session, ledger_summary(scope, party)):
                values = {"row_type": "party_ledger", "party_type": party, **row._mapping}
                yield [values.get(column) for column in COLUMNS]


def tag(element, name, value):
    SubElement(element, name).text = INVALID_XML.sub("", str(value))


def voucher_xml(kind, row, settings):
    sale = kind == "Sales"
    direction = 1 if sale else -1
    message = Element("TALLYMESSAGE")
    voucher = SubElement(message, "VOUCHER", {"VCHTYPE": kind, "ACTION": "Create", "OBJVIEW": "Accounting Voucher View"})
    tag(voucher, "DATE", row.date.strftime("%Y%m%d"))
    tag(voucher, "GUID", row.voucher_id)
    tag(voucher, "VOUCHERTYPENAME", kind)
    tag(voucher, "VOUCHERNUMBER", row.invoice_no)
    tag(voucher, "PARTYLEDGERNAME", row.party_name)
    tag(voucher, "PERSISTEDVIEW", "Accounting Voucher View")
    tag(voucher, "ISINVOICE", "No")
    tag(voucher, "NARRATION", f"Pharmacy Cloud branch {row.branch_id} invoice {row.invoice_no}")
    for name, amount in (
        (row.party_name, -direction * row.grand_total),
        (settings.get("sales_ledger" if sale else "purchase_ledger") or kind, direction * row.taxable_amount),
        (settings.get("output_gst_ledger" if sale else "input_gst_ledger") or ("Output GST" if sale else "Input GST"),
         direction * row.gst_total),
    ):
        if amount:
            entry = SubElement(voucher, "ALLLEDGERENTRIES.LIST")
            tag(entry, "LEDGERNAME", name)
            tag(entry, "ISDEEMEDPOSITIVE", "Yes" if amount < 0 else "No")
            tag(entry, "AMOUNT", f"{amount:.2f}")
    return tostring(message, encoding="utf-8")


async def tally_xml(request, scope, settings):
    yield (b'<?xml version="1.0" encoding="UTF-8"?>'
           b'<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>'
           b'<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME></REQUESTDESC><REQUESTDATA>')
    async with request.app.state.sessions() as session:
        await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        for kind in ("Sales", "Purchase"):
            async for row in session_rows(session, vouchers(scope, kind)):
                if row.grand_total:
                    yield voucher_xml(kind, row, settings)
    yield b"</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"


@router.get("/tally", dependencies=[Depends(require_feature("tally_export_enabled"))])
async def export_tally(
    request: Request, context: Context, repo: Repository, from_date: date, to_date: date,
    branch_id: UUID | None = None, format: Literal["csv", "xml"] = "csv",
):
    scope = await reporting_scope(repo, context, branch_id, from_date, to_date)
    settings = context.tenant.settings.get("tally")
    await repo.session.close()
    if format == "csv":
        return stream_csv("tally-accounting-summary", COLUMNS, tally_rows(request, scope))
    return StreamingResponse(
        tally_xml(request, scope, settings if isinstance(settings, dict) else {}),
        media_type="application/xml", headers=attachment("tally-vouchers.xml"),
    )
