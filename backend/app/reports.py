import csv
from datetime import date, datetime
from io import StringIO
from typing import Annotated, AsyncIterable, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.dependencies import Context, Repository
from app.models import Branch
from app.report_data import PAYMENT_MODES, PURCHASE_REPORTS, REPORTS, ReportScope, report_rows, tenant_zone
from app.transactions import branch_id_for

router = APIRouter(prefix="/api/v1", tags=["reports"])
ReportName = Literal[
    "daily-sales", "item-sales", "purchases", "low-stock", "near-expiry", "supplier-outstanding",
    "daily-collections", "margin-summary", "family-sales",
]
DayWindow = Annotated[int, Query(ge=0, le=3650)]


async def reporting_scope(repo, context, branch_id, from_date, to_date, *, purchase_report=False):
    if context.role not in {"owner_admin", "accountant"} and not (
        purchase_report and context.role == "purchase_manager"
    ):
        raise HTTPException(403, "Report access denied")
    if context.role == "owner_admin" and context.user.branch_id is None:
        if branch_id is not None and await repo.get(Branch, branch_id) is None:
            raise HTTPException(403, "Branch access denied")
    else:
        branch_id = await branch_id_for(repo, context, branch_id)
    zone = tenant_zone(context.tenant)
    return ReportScope(repo, branch_id, zone, datetime.now(zone).date(), from_date, to_date)


def csv_value(value):
    if isinstance(value, str) and (value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n"))):
        return "'" + value
    return value


def attachment(filename: str) -> dict[str, str]:
    return {"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"}


def stream_csv(filename: str, columns, rows: AsyncIterable) -> StreamingResponse:
    async def encode():
        buffer = StringIO(newline="")
        writer = csv.writer(buffer)
        writer.writerow(columns)
        yield buffer.getvalue()
        async for row in rows:
            buffer.seek(0)
            buffer.truncate(0)
            writer.writerow(csv_value(value) for value in row)
            yield buffer.getvalue()

    return StreamingResponse(encode(), media_type="text/csv", headers=attachment(f"{filename}.csv"))


async def session_rows(session, query):
    result = await session.stream(query, execution_options={"yield_per": 500})
    try:
        async for row in result:
            yield row
    finally:
        await result.close()


async def stream_rows(request: Request, query):
    async with request.app.state.sessions() as session:
        async for row in session_rows(session, query):
            yield row


def collection_totals(rows: list[dict]) -> dict:
    breakdown = {mode: {"inflows": 0, "outflows": 0, "net": 0} for mode in PAYMENT_MODES}
    for row in rows:
        mode = breakdown[row["mode"]]
        for field in mode:
            mode[field] += row[field]
    return {
        "by_mode": breakdown,
        "cash_book": {field: sum(mode[field] for mode in breakdown.values()) for field in ("inflows", "outflows", "net")},
    }


@router.get("/reports/{report}")
async def run_report(
    report: ReportName, request: Request, context: Context, repo: Repository,
    from_date: date | None = None, to_date: date | None = None, branch_id: UUID | None = None,
    format: Literal["json", "csv"] = "json", days: DayWindow = 90,
):
    if report == "family-sales" and context.support_mode:
        raise HTTPException(403, "Customer account access is unavailable in support mode")
    scope = await reporting_scope(repo, context, branch_id, from_date, to_date,
                                  purchase_report=report in PURCHASE_REPORTS)
    query = REPORTS[report](scope, days)
    if format == "csv":
        await repo.session.close()
        return stream_csv(report, query.selected_columns.keys(), stream_rows(request, query))
    rows = await report_rows(scope, query)
    data = {"report": report, "branch_id": scope.branch_id, "items": rows}
    if report == "daily-collections":
        data.update(collection_totals(rows))
    return data


@router.get("/exports/reports/{report}")
async def export_report(
    report: ReportName, request: Request, context: Context, repo: Repository,
    from_date: date | None = None, to_date: date | None = None, branch_id: UUID | None = None,
    days: DayWindow = 90,
):
    return await run_report(report, request, context, repo, from_date, to_date, branch_id, "csv", days)
