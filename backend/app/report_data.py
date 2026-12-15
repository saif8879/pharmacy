from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from sqlalchemy import Date, and_, case, cast, func, select, true

from app.models import AuditLog, Branch, Customer, Item, ItemBatch, LedgerEntry, Payment, Purchase, Sale, SaleItem, Supplier, Tenant
from app.repository import TenantRepository

SALE_STATES = ("completed", "partially_returned", "returned")
PURCHASE_STATES = ("completed", "returned")
PAYMENT_MODES = ("cash", "upi", "card", "bank_transfer")


def tenant_zone(tenant: Tenant) -> ZoneInfo:
    try:
        return ZoneInfo(tenant.settings.get("timezone") or "Asia/Kolkata")
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        return ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class ReportScope:
    repo: TenantRepository
    branch_id: UUID | None
    zone: ZoneInfo
    today: date
    from_date: date | None = None
    to_date: date | None = None

    def __post_init__(self):
        if self.from_date and self.to_date and self.from_date > self.to_date:
            raise HTTPException(422, "from_date must be on or before to_date")

    def by_branch(self, model):
        query = self.repo.select(model)
        return query if self.branch_id is None else query.where(model.branch_id == self.branch_id)

    def day(self, column):
        return cast(func.timezone(self.zone.key, column), Date)

    def period(self, query, column, *, timestamp=False, opening=False):
        if self.from_date and not opening:
            value = datetime.combine(self.from_date, time.min, self.zone) if timestamp else self.from_date
            query = query.where(column >= value)
        if self.to_date:
            if timestamp and self.to_date < date.max:
                query = query.where(column < datetime.combine(self.to_date + timedelta(days=1), time.min, self.zone))
            else:
                value = datetime.combine(self.to_date, time.max, self.zone) if timestamp else self.to_date
                query = query.where(column <= value)
        return query

    def sales(self):
        query, posted_at = self.posted(Sale, "sale", "sale.completed", SALE_STATES)
        return self.period(query, posted_at, timestamp=True), posted_at

    def posted(self, model, entity, action, states):
        events = self.repo.select(AuditLog).where(AuditLog.entity_type == entity, AuditLog.action == action)
        postings = events.with_only_columns(
            AuditLog.entity_id, func.min(AuditLog.created_at).label("posted_at"),
        ).group_by(AuditLog.entity_id).subquery()
        query = self.by_branch(model).where(model.status.in_(states)).outerjoin(
            postings, postings.c.entity_id == model.id,
        )
        return query, func.coalesce(postings.c.posted_at, model.created_at)

    def purchases(self):
        return self.period(self.by_branch(Purchase).where(Purchase.status.in_(PURCHASE_STATES)), Purchase.invoice_date)

    def payments(self):
        return self.period(self.by_branch(Payment).where(Payment.mode.in_(PAYMENT_MODES)), Payment.paid_at,
                           timestamp=True)


def daily_sales(scope, days):
    query, posted_at = scope.sales()
    day = scope.day(posted_at)
    amounts = ("subtotal", "discount_total", "tax_total", "grand_total", "paid_amount", "due_amount")
    return query.with_only_columns(
        day.label("date"), func.count().label("invoice_count"),
        *(func.sum(getattr(Sale, name)).label(name) for name in amounts),
    ).group_by(day).order_by(day)


def family_id():
    return func.coalesce(Customer.family_primary_id, Customer.id)


def family_label():
    return func.coalesce(Customer.family_name, Customer.name + " family")


def family_sales(scope, days):
    # Resolve each invoice to one current primary, regardless of lines, tenders or dependents.
    profiles = scope.repo.select(Customer).with_only_columns(Customer.id, family_id().label("primary_id")).subquery()
    roots = scope.repo.select(Customer).with_only_columns(
        Customer.id, Customer.name, family_label().label("family"),
    ).subquery()
    sales, _ = scope.sales()
    return sales.join(profiles, profiles.c.id == Sale.customer_id).join(
        roots, roots.c.id == profiles.c.primary_id,
    ).with_only_columns(
        roots.c.id.label("primary_customer_id"), roots.c.family, roots.c.name.label("primary_customer"),
        func.sum(Sale.paid_amount + Sale.due_amount).label("total_purchases"),
        func.sum(Sale.paid_amount).label("paid_amount"), func.sum(Sale.due_amount).label("due_amount"),
        func.count().label("invoice_count"),
    ).group_by(roots.c.id, roots.c.family, roots.c.name).order_by(roots.c.family, roots.c.id)


def sold_lines(scope):
    query, _ = scope.sales()
    sales = query.with_only_columns(Sale.id).subquery()
    return scope.repo.select(SaleItem).join(sales, sales.c.id == SaleItem.sale_id)


def item_amounts():
    qty = SaleItem.qty - SaleItem.returned_qty
    fraction = SaleItem.returned_qty / SaleItem.qty
    gross = SaleItem.qty * SaleItem.unit_price
    tax = SaleItem.tax_amount - func.round(SaleItem.tax_amount * fraction, 2)
    net = SaleItem.line_total - func.round(SaleItem.line_total * fraction, 2) - tax
    return qty, gross - func.round(gross * fraction, 2), tax, net


def item_sales(scope, days):
    items = scope.repo.select(Item).with_only_columns(Item.id, Item.brand_name).subquery()
    qty, gross, tax, net = item_amounts()
    return sold_lines(scope).outerjoin(items, items.c.id == SaleItem.item_id).with_only_columns(
        items.c.id.label("item_id"), func.coalesce(items.c.brand_name, SaleItem.service_name).label("brand_name"), func.sum(qty).label("qty_sold"),
        func.sum(gross).label("gross_sales"), func.sum(tax).label("tax"), func.sum(net).label("net_revenue"),
    ).group_by(items.c.id, items.c.brand_name, SaleItem.service_name).order_by(func.sum(qty).desc(), func.sum(net).desc(), items.c.id)


def purchases(scope, days):
    suppliers = scope.repo.select(Supplier).with_only_columns(Supplier.id, Supplier.name).subquery()
    return scope.purchases().join(suppliers, suppliers.c.id == Purchase.supplier_id).with_only_columns(
        Purchase.invoice_date.label("date"), suppliers.c.id.label("supplier_id"), suppliers.c.name.label("supplier"),
        func.count().label("invoice_count"), func.sum(Purchase.subtotal).label("subtotal"),
        func.sum(Purchase.tax_total).label("tax_total"), func.sum(Purchase.grand_total).label("grand_total"),
        func.sum(Purchase.paid_amount).label("paid_amount"), func.sum(Purchase.due_amount).label("due_amount"),
    ).group_by(Purchase.invoice_date, suppliers.c.id, suppliers.c.name).order_by(Purchase.invoice_date, suppliers.c.id)


def low_stock(scope, days):
    branches = scope.repo.select(Branch).where(Branch.is_active.is_(True))
    if scope.branch_id is not None:
        branches = branches.where(Branch.id == scope.branch_id)
    branches = branches.with_only_columns(Branch.id, Branch.name).subquery()
    stock = scope.by_branch(ItemBatch).with_only_columns(
        ItemBatch.branch_id, ItemBatch.item_id, func.sum(ItemBatch.qty_on_hand).label("quantity"),
    ).group_by(ItemBatch.branch_id, ItemBatch.item_id).subquery()
    quantity = func.coalesce(stock.c.quantity, 0)
    shortfall = Item.reorder_level - quantity
    return scope.repo.select(Item).join(branches, true()).outerjoin(
        stock, and_(stock.c.item_id == Item.id, stock.c.branch_id == branches.c.id),
    ).where(Item.is_active.is_(True), quantity <= Item.reorder_level).with_only_columns(
        branches.c.id.label("branch_id"), branches.c.name.label("branch"), Item.id.label("item_id"),
        Item.brand_name, Item.reorder_level, quantity.label("current_stock"), shortfall.label("shortfall"),
    ).order_by(shortfall.desc(), Item.brand_name, branches.c.id, Item.id)


def near_expiry(scope, days):
    items = scope.repo.select(Item).with_only_columns(Item.id, Item.brand_name).subquery()
    maximum = min(scope.today.toordinal() + days, date.max.toordinal())
    return scope.period(scope.by_branch(ItemBatch), ItemBatch.expiry_date).join(
        items, items.c.id == ItemBatch.item_id,
    ).where(
        ItemBatch.qty_on_hand > 0, ItemBatch.expiry_date >= scope.today,
        ItemBatch.expiry_date <= date.fromordinal(maximum),
    ).with_only_columns(
        ItemBatch.id.label("batch_id"), ItemBatch.branch_id, ItemBatch.item_id, items.c.brand_name, ItemBatch.batch_no,
        ItemBatch.expiry_date, ItemBatch.qty_on_hand, ItemBatch.purchase_rate,
        (ItemBatch.qty_on_hand * ItemBatch.purchase_rate).label("stock_value_at_risk"),
    ).order_by(ItemBatch.expiry_date, ItemBatch.id)


def supplier_outstanding(scope, days):
    suppliers = scope.repo.select(Supplier).where(
        Supplier.id.in_(scope.by_branch(Purchase).with_only_columns(Purchase.supplier_id)),
    ).subquery()
    totals = scope.purchases().with_only_columns(
        Purchase.supplier_id, func.sum(Purchase.grand_total).label("total_purchases"),
    ).group_by(Purchase.supplier_id).subquery()
    invoices = scope.by_branch(Purchase).with_only_columns(Purchase.id, Purchase.supplier_id).subquery()
    paid = scope.payments().where(Payment.reference_type.in_(("purchase", "purchase_return"))).join(
        invoices, invoices.c.id == Payment.reference_id,
    ).with_only_columns(
        invoices.c.supplier_id,
        func.sum(case((Payment.direction == "outflow", Payment.amount), else_=-Payment.amount)).label("paid"),
    ).group_by(invoices.c.supplier_id).subquery()
    balance = scope.period(
        scope.by_branch(LedgerEntry).where(LedgerEntry.party_type == "supplier"),
        LedgerEntry.entry_date, timestamp=True, opening=True,
    ).with_only_columns(
        LedgerEntry.party_id, func.sum(LedgerEntry.credit - LedgerEntry.debit).label("net_payable"),
    ).group_by(LedgerEntry.party_id).subquery()
    return select(
        suppliers.c.id.label("supplier_id"), suppliers.c.name.label("supplier"),
        func.coalesce(totals.c.total_purchases, 0).label("total_purchases"),
        func.coalesce(paid.c.paid, 0).label("paid"),
        func.coalesce(balance.c.net_payable, 0).label("net_payable"),
    ).select_from(suppliers).outerjoin(totals, totals.c.supplier_id == suppliers.c.id).outerjoin(
        paid, paid.c.supplier_id == suppliers.c.id,
    ).outerjoin(
        balance, balance.c.party_id == suppliers.c.id,
    ).order_by(suppliers.c.name, suppliers.c.id)


def daily_collections(scope, days):
    day = scope.day(Payment.paid_at)
    inflow = func.sum(case((Payment.direction == "inflow", Payment.amount), else_=0))
    outflow = func.sum(case((Payment.direction == "outflow", Payment.amount), else_=0))
    return scope.payments().with_only_columns(
        day.label("date"), Payment.mode, inflow.label("inflows"), outflow.label("outflows"),
        (inflow - outflow).label("net"),
    ).group_by(day, Payment.mode).order_by(day, Payment.mode)


def margin_summary(scope, days):
    items = scope.repo.select(Item).with_only_columns(Item.id, Item.brand_name).subquery()
    batches = scope.by_branch(ItemBatch).with_only_columns(ItemBatch.id, ItemBatch.purchase_rate).subquery()
    qty, _, _, net = item_amounts()
    cost = func.sum(qty * func.coalesce(SaleItem.unit_cost, batches.c.purchase_rate))
    revenue = func.sum(net)
    profit = revenue - cost
    return sold_lines(scope).outerjoin(items, items.c.id == SaleItem.item_id).outerjoin(
        batches, batches.c.id == SaleItem.batch_id,
    ).with_only_columns(
        items.c.id.label("item_id"), func.coalesce(items.c.brand_name, SaleItem.service_name).label("brand_name"), func.sum(qty).label("qty_sold"),
        revenue.label("net_revenue"), cost.label("cost"), profit.label("gross_profit"),
        func.round(100 * profit / func.nullif(revenue, 0), 2).label("margin_pct"),
    ).group_by(items.c.id, items.c.brand_name, SaleItem.service_name).order_by(profit.desc(), items.c.id)


REPORTS = {
    "family-sales": family_sales,
    "daily-sales": daily_sales, "item-sales": item_sales, "purchases": purchases, "low-stock": low_stock,
    "near-expiry": near_expiry, "supplier-outstanding": supplier_outstanding,
    "daily-collections": daily_collections, "margin-summary": margin_summary,
}
PURCHASE_REPORTS = {"purchases", "low-stock", "near-expiry", "supplier-outstanding"}


async def report_rows(scope, query):
    return [dict(row) for row in (await scope.repo.session.execute(query)).mappings()]
