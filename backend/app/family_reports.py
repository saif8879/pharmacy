"""Accrual figures from net sale lines. Cash movement uses payment dates."""

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from typing import Literal
from xml.sax.saxutils import escape

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy import case, func, select
from starlette.concurrency import run_in_threadpool

from app.dependencies import Repository, accessible_branches
from app.family import Business, completed, contacts, invoices, log
from app.models import BusinessContact, Customer, Expense, FamilyGrant, Item, Payment, Sale, SaleItem
from app.report_data import ReportScope, SALE_STATES, item_amounts, tenant_zone
from app.reports import attachment, csv_value
from app.transactions import commit

router = APIRouter(prefix="/api/v1/family", tags=["Family reporting"])
Period = Literal["day", "week", "month", "year"]
DAY = timedelta(days=1)
ZERO = Decimal("0.00")


def dates(anchor, period):
    if anchor.year < 1900 or anchor.year > 9998:
        raise HTTPException(422, "Choose a supported year")
    if period == "year":
        return date(anchor.year, 1, 1), date(anchor.year, 12, 31)
    if period == "month":
        first = anchor.replace(day=1)
        return first, (first + 32 * DAY).replace(day=1) - DAY
    if period == "week":
        first = anchor - anchor.weekday() * DAY
        return first, first + 6 * DAY
    return anchor, anchor


def empty():
    return dict(
        invoices=0,
        sales=ZERO,
        revenue=ZERO,
        collected=ZERO,
        expenses=ZERO,
        cogs=ZERO,
        gross_profit=ZERO,
        net_profit=ZERO,
    )


def visible(values, finance, turnover):
    if finance:
        return values
    return {key: values[key] for key in (("invoices", "sales", "revenue") if turnover else ("invoices",))}


def summary(days, first, last):
    result = empty()
    for day, row in days.items():
        if first <= day <= last:
            for key in result:
                result[key] += row[key]
    return result


def sales_in(bounds, ids):
    posted = func.coalesce(Sale.completed_at, Sale.created_at)
    query = bounds.repo.select(Sale).where(Sale.branch_id.in_(ids), Sale.status.in_(SALE_STATES))
    return bounds.period(query, posted, timestamp=True), posted


async def amounts(bounds, branches):
    query, posted = sales_in(bounds, branches)
    day = bounds.day(posted)
    qty, _, _, net = item_amounts()
    rows = defaultdict(lambda: defaultdict(empty))
    query = query.join(SaleItem, (Sale.id == SaleItem.sale_id) & (SaleItem.tenant_id == Sale.tenant_id))
    # Use one row per invoice before counting invoices or summing their balances.
    bills = (
        query.with_only_columns(
            Sale.id,
            Sale.branch_id,
            day.label("day"),
            (Sale.paid_amount + Sale.due_amount).label("sales"),
            func.sum(net).label("revenue"),
            func.sum(qty * SaleItem.unit_cost).label("cogs"),
        )
        .where(Sale.status != "returned")
        .group_by(Sale.id, day)
        .subquery()
    )
    for branch, at, count, total, revenue, cost in await bounds.repo.session.execute(
        select(
            bills.c.branch_id,
            bills.c.day,
            func.count(),
            func.sum(bills.c.sales),
            func.sum(bills.c.revenue),
            func.sum(bills.c.cogs),
        ).group_by(bills.c.branch_id, bills.c.day)
    ):
        rows[branch][at].update(
            invoices=count,
            sales=total,
            revenue=revenue,
            cogs=cost,
            gross_profit=revenue - cost,
            net_profit=revenue - cost,
        )
    day = bounds.day(Payment.paid_at)
    payments = bounds.payments().where(
        Payment.branch_id.in_(branches), Payment.reference_type.in_(("sale", "sale_return"))
    )
    signed = case((Payment.direction == "inflow", Payment.amount), else_=-Payment.amount)
    for branch, at, value in await bounds.repo.session.execute(
        payments.with_only_columns(Payment.branch_id, day, func.sum(signed)).group_by(Payment.branch_id, day)
    ):
        rows[branch][at]["collected"] = value
    expenses = bounds.period(
        bounds.repo.select(Expense).where(Expense.branch_id.in_(branches), Expense.voided_at.is_(None)),
        Expense.incurred_on,
    )
    for branch, at, value in await bounds.repo.session.execute(
        expenses.with_only_columns(Expense.branch_id, Expense.incurred_on, func.sum(Expense.amount)).group_by(
            Expense.branch_id, Expense.incurred_on
        )
    ):
        row = rows[branch][at]
        row["expenses"] = value
        row["net_profit"] -= value
    return rows


async def records(repo, query):
    return [dict(r) for r in (await repo.session.execute(query)).mappings()]


def rankings(bounds, branch, finance, turnover):
    sales, _ = sales_in(bounds, [branch])
    sales = sales.where(Sale.status != "returned")
    value = func.sum(Sale.paid_amount + Sale.due_amount)
    people = sales.join(Customer, (Sale.customer_id == Customer.id) & (Sale.tenant_id == Customer.tenant_id))
    people = (
        people.with_only_columns(
            Customer.id,
            Customer.name,
            func.count().label("invoices"),
            value.label("sales"),
            func.sum(Sale.due_amount).label("pending_now"),
        )
        .group_by(Customer.id)
        .order_by(value.desc(), Customer.id)
    )
    qty, _, _, net = item_amounts()
    name = func.coalesce(Item.brand_name, SaleItem.service_name)
    columns = [name.label("name"), func.sum(qty).label("quantity")]
    if turnover:
        columns.append(func.sum(net).label("revenue"))
    if finance:
        columns.append(func.sum(net - qty * SaleItem.unit_cost).label("gross_profit"))
    goods = (
        sales.join(SaleItem, (SaleItem.sale_id == Sale.id) & (SaleItem.tenant_id == Sale.tenant_id))
        .outerjoin(Item, (Item.id == SaleItem.item_id) & (Item.tenant_id == SaleItem.tenant_id))
        .with_only_columns(*columns)
        .group_by(Item.id, name)
        .having(func.sum(qty) > 0)
        .order_by(func.sum(qty).desc(), name)
    )
    return people, goods


async def report_data(scope, repo, anchor, period, *, export=False):
    zone = tenant_zone(scope.actor.tenant)
    today = datetime.now(zone).date()
    if anchor and anchor > today:
        raise HTTPException(422, "Choose today or an earlier reporting date")
    if anchor and anchor.year <= 1900:
        raise HTTPException(422, "Choose a year after 1900")
    start, end = dates(anchor or today, period)
    end = min(end, today)
    previous, last = dates(start - DAY, period)
    bounds = ReportScope(repo, None, zone, today, previous, end)
    branches = list(await repo.session.scalars(accessible_branches(repo, scope.actor.user)))
    grants = {
        g.branch_id: g
        for g in await repo.session.scalars(
            repo.select(FamilyGrant).where(FamilyGrant.user_id == scope.actor.user_id)
        )
    }
    data = await amounts(bounds, [b.id for b in branches])
    comparison = []
    for branch in branches:
        other = grants.get(branch.id)
        if not other and scope.role != "owner":
            continue
        finance = scope.financial and (scope.role == "owner" or other.financial)
        turnover = finance or (scope.role != "viewer" and other.role != "viewer")
        comparison.append({"name": branch.name, **visible(summary(data[branch.id], start, end), finance, turnover)})
    days = data[scope.branch]
    finance = scope.financial
    turnover = finance or scope.role != "viewer"

    def show(first, final):
        return visible(summary(days, first, final), finance, turnover)

    trend = []
    pointer = start
    while pointer <= end:
        until = min(end, dates(pointer, "month")[1]) if period == "year" else pointer
        trend.append({"date": pointer, **show(pointer, until)})
        pointer = until + DAY
    selected = ReportScope(repo, scope.branch, zone, today, start, end)
    people, goods = rankings(selected, scope.branch, finance, turnover)
    sales = completed(repo, scope.branch)
    contacts_here = contacts(repo, scope.branch)
    customer_ids = (
        sales.with_only_columns(Sale.customer_id)
        .where(Sale.customer_id.is_not(None))
        .union(contacts_here.with_only_columns(BusinessContact.customer_id))
        .subquery()
    )
    result = {
        "start": start,
        "end": end,
        "previous_start": previous,
        "previous_end": last,
        "period": period,
        "current": show(start, end),
        "previous": show(previous, last),
        "trend": trend,
        "businesses": comparison,
        "products": await records(repo, goods if export else goods.limit(8)),
        "customer_count": await repo.session.scalar(select(func.count()).select_from(customer_ids)),
    }
    if scope.role != "viewer":
        customers = await records(repo, people if export else people.limit(8))
        for row in customers:
            if not finance:
                row.pop("pending_now")
        result["customers"] = customers
        result["follow_ups"] = await repo.session.scalar(
            contacts_here.where(BusinessContact.follow_up <= today).with_only_columns(
                func.count(BusinessContact.id)
            )
        )
    if turnover:
        month = ReportScope(repo, scope.branch, zone, today, today.replace(day=1), today)
        current, at = sales_in(month, [scope.branch])
        total = Sale.paid_amount + Sale.due_amount
        result["today"], result["month"] = (
            await repo.session.execute(
                current.with_only_columns(
                    func.coalesce(func.sum(total).filter(month.day(at) == today), 0),
                    func.coalesce(func.sum(total), 0),
                )
            )
        ).one()
    if finance:
        result["outstanding"] = await repo.session.scalar(
            sales.with_only_columns(func.coalesce(func.sum(Sale.due_amount), 0))
        )
        result["categories"] = await records(
            repo,
            selected.by_branch(Expense)
            .where(Expense.incurred_on.between(start, end), Expense.voided_at.is_(None))
            .with_only_columns(Expense.category, func.sum(Expense.amount).label("expenses"))
            .group_by(Expense.category)
            .order_by(Expense.category),
        )
    if export and scope.role != "viewer":
        result["invoices"] = await records(
            repo,
            selected.period(
                invoices(repo, scope.branch), func.coalesce(Sale.completed_at, Sale.created_at), timestamp=True
            ),
        )
        if finance:
            result["expense_register"] = await records(
                repo,
                selected.by_branch(Expense)
                .where(Expense.incurred_on.between(start, end), Expense.voided_at.is_(None))
                .with_only_columns(Expense.incurred_on, Expense.category, Expense.description, Expense.amount)
                .order_by(Expense.incurred_on),
            )
    return result


@router.get("/{branch_id}/report")
async def report(scope: Business, repo: Repository, period: Period = "month", anchor: date | None = None):
    return await report_data(scope, repo, anchor, period)


def sections(data):
    yield (
        "Performance",
        [
            {"period": str(data[prefix + "start"]) + " to " + str(data[prefix + "end"]), **data[key]}
            for prefix, key in (("", "current"), ("previous_", "previous"))
        ],
    )
    yield (
        "Current balances",
        [{key: data[key] for key in ("today", "month", "outstanding", "customer_count") if key in data}],
    )
    for key in ("trend", "businesses", "customers", "products", "invoices", "categories", "expense_register"):
        if data.get(key):
            yield key.replace("_", " ").title(), data[key]


def workbook(data, name):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    output = BytesIO()
    book = Workbook()
    book.remove(book.active)
    for title, rows in sections(data):
        sheet = book.create_sheet(title)
        keys = list(dict.fromkeys(k for r in rows for k in r if k != "id"))
        sheet.append([csv_value(name), str(data["start"]), str(data["end"])])
        sheet.append([k.replace("_", " ").title() for k in keys])
        sheet.freeze_panes = "A3"
        for n, cell in enumerate(sheet[2], 1):
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="075E54")
            sheet.column_dimensions[get_column_letter(n)].width = 30 if n == 1 else 22
        for row in rows:
            sheet.append(
                [v.isoformat() if isinstance(v, datetime) else csv_value(v) for v in (row.get(k) for k in keys)]
            )
    book.save(output)
    return output.getvalue()


def pdf(data, name):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

    output = BytesIO()
    doc = SimpleDocTemplate(
        output, pagesize=landscape(A4), leftMargin=30, rightMargin=30, topMargin=32, bottomMargin=32
    )
    styles = getSampleStyleSheet()
    styles["Normal"].fontSize = 8
    heading = styles["Normal"].clone("column", textColor=colors.white)
    story = [
        Paragraph(escape(name), styles["Title"]),
        Paragraph(
            f"{data['start']} to {data['end']} · INR · Sales include tax. Revenue excludes tax.", styles["Normal"]
        ),
    ]
    for title, rows in sections(data):
        keys = list(dict.fromkeys(k for r in rows for k in r if k != "id"))
        cells = [[Paragraph(k.replace("_", " ").title(), heading) for k in keys]]
        for row in rows:
            values = [row.get(k, "") for k in keys]
            cells.append(
                [
                    Paragraph(escape(str(v) if not isinstance(v, Decimal) else f"{v:,.2f}"), styles["Normal"])
                    for v in values
                ]
            )
        table = LongTable(cells, repeatRows=1, colWidths=[doc.width / len(keys)] * len(keys))
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#075E54")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#ECFDF5")]),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]
            )
        )
        story.extend([Paragraph(title, styles["Heading2"]), table, Spacer(1, 8)])
    doc.build(story)
    return output.getvalue()


@router.get("/{branch_id}/export/{format}")
async def export(
    format: Literal["xlsx", "pdf"],
    scope: Business,
    repo: Repository,
    request: Request,
    period: Period = "month",
    anchor: date | None = None,
):
    from app.models import Branch

    scope.require("manager", "accountant", finance=True)
    name = (await repo.get(Branch, scope.branch)).name
    data = await report_data(scope, repo, anchor, period, export=True)
    await log(
        repo,
        request,
        scope.actor,
        scope.branch,
        "report_export",
        scope.branch,
        start=data["start"],
        end=data["end"],
        format=format,
    )
    await commit(repo)
    content = await run_in_threadpool(pdf if format == "pdf" else workbook, data, name)
    mime = (
        "application/pdf"
        if format == "pdf"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    return Response(content, media_type=mime, headers=attachment(f"business-{data['start']}.{format}"))
