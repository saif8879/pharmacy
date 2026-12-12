import csv
import math
from datetime import UTC, date, datetime
from io import BytesIO, StringIO
from pathlib import PurePath
from typing import Annotated
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException
from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.audit import record_audit_log
from app.custom_fields import definition_query, validate_custom_fields
from app.dependencies import Repository, TenantContext, require_feature, require_roles
from app.features import tenant_features
from app.master_schemas import Code, ItemCreate, ItemPatch
from app.models import Item, ItemBatch, Tenant
from app.schemas import Input
from app.transaction_schemas import Money, Quantity
from app.transactions import after_commit, change_stock, commit, lock_branch

router = APIRouter(prefix="/api/v1/imports", tags=["imports"],
                   dependencies=[Depends(require_feature("bulk_import_enabled"))])
Importer = Annotated[TenantContext, Depends(require_roles("owner_admin", "purchase_manager"))]
ITEM_COLUMNS = (
    "item_code", "barcode", "brand_name", "generic_name", "company_name", "category",
    "schedule", "hsn_code", "gst_rate", "reorder_level", "rack_location", "is_active",
)
BATCH_COLUMNS = ("batch_no", "expiry_date", "qty", "mrp", "purchase_rate", "sale_rate")
MAX_FILE_SIZE = 5 * 1024 * 1024
MAX_ROWS = 2000
MAX_COLUMNS = 250


class OpeningBatch(Input):
    batch_no: Code
    expiry_date: date
    qty: Quantity
    mrp: Money
    purchase_rate: Money
    sale_rate: Money


def clean_cell(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    return value.strip() if isinstance(value, str) else value


def tabular_rows(records):
    header = [str(value or "").strip() for value in next(records, ())]
    while header and not header[-1]:
        header.pop()
    if not header or "item_code" not in header:
        raise HTTPException(422, "The header must include item_code")
    if len(header) > MAX_COLUMNS or "" in header or len(set(header)) != len(header):
        raise HTTPException(422, "Column headers must be unique and non-empty")
    rows = []
    for number, cells in enumerate(records, start=2):
        if number > MAX_ROWS + 1:
            raise HTTPException(422, f"Upload at most {MAX_ROWS} rows per file")
        values = [clean_cell(value) for value in cells]
        if any(value not in (None, "") for value in values):
            overflow = any(value not in (None, "") for value in values[len(header):])
            rows.append((number, dict(zip(header, values, strict=False)), overflow))
    return header, rows


def workbook_rows(data):
    with ZipFile(BytesIO(data)) as archive:
        if sum(member.file_size for member in archive.infolist()) > 20 * 1024 * 1024:
            raise HTTPException(413, "The expanded workbook is too large")
    workbook = load_workbook(BytesIO(data), read_only=True, keep_links=False)
    try:
        sheet = workbook.worksheets[0]
        if sheet.max_column and sheet.max_column > MAX_COLUMNS:
            raise HTTPException(422, f"Use at most {MAX_COLUMNS} columns")
        return tabular_rows(sheet.iter_rows(max_col=MAX_COLUMNS + 1, values_only=True))
    finally:
        workbook.close()


def read_upload(filename, data):
    try:
        match PurePath(filename or "").suffix.lower():
            case ".csv":
                return tabular_rows(iter(csv.reader(StringIO(data.decode("utf-8-sig"), newline=""), strict=True)))
            case ".xlsx":
                return workbook_rows(data)
    except (UnicodeError, csv.Error, BadZipFile, InvalidFileException, DefusedXmlException,
            ValueError, KeyError, IndexError, SyntaxError) as error:
        raise HTTPException(422, "Unable to read the CSV or XLSX file") from error
    raise HTTPException(422, "Upload a .csv or .xlsx file")


async def definition_columns(repo):
    tenant = await repo.get(Tenant, repo.tenant_id)
    if not tenant_features(tenant)["custom_fields_enabled"]:
        return {}
    columns = {}
    for entity, prefix in (("item", "cf_"), ("batch", "batch_cf_")):
        for definition in await repo.session.scalars(definition_query(repo, entity)):
            columns[prefix + definition.field_key] = definition
    return columns


def custom_value(kind, value):
    if kind == "boolean":
        choices = {"true": True, "false": False, "yes": True, "no": False, "1": True, "0": False}
        return choices.get(str(value).lower(), value)
    if kind == "number":
        try:
            number = float(value)
            return number if math.isfinite(number) else value
        except (ValueError, TypeError):
            return value
    if kind == "multi_select":
        return [part.strip() for part in str(value).split("|")]
    return str(value)


def custom_values(row, columns, entity):
    return {
        definition.field_key: custom_value(definition.field_type, row[column])
        for column, definition in columns.items() if definition.entity_type == entity and column in row
    }


async def apply_row(repo, actor, branch, row, columns):
    data = {key: row[key] for key in ITEM_COLUMNS if key in row}
    for key in ITEM_COLUMNS:
        if key in data and key not in {"is_active", "gst_rate", "reorder_level"}:
            data[key] = str(data[key])
    code = data.get("item_code")
    if not code:
        raise HTTPException(422, "item_code is required")
    item = await repo.session.scalar(repo.select(Item).where(Item.item_code == code).with_for_update())
    payload = (ItemCreate if item is None else ItemPatch).model_validate(data)
    fields = payload.model_dump(exclude_unset=True, exclude={"custom_fields"})
    fields["custom_fields"] = await validate_custom_fields(
        repo, "item", custom_values(row, columns, "item"), existing=item.custom_fields if item else None,
    )
    status = "created" if item is None else "updated"
    if item is None:
        item = Item(**fields)
        repo.add(item)
    elif all(getattr(item, name) == value for name, value in fields.items()):
        status = "unchanged"
    else:
        for name, value in fields.items():
            setattr(item, name, value)
        item.updated_at = datetime.now(UTC)
    await repo.session.flush()

    batch_data = {key: row[key] for key in BATCH_COLUMNS if key in row}
    batch_custom = custom_values(row, columns, "batch")
    if not batch_data and not batch_custom:
        return item.id, status, None
    if "batch_no" in batch_data:
        batch_data["batch_no"] = str(batch_data["batch_no"])
    opening = OpeningBatch.model_validate(batch_data)
    batch = await repo.session.scalar(repo.select(ItemBatch).where(
        ItemBatch.branch_id == branch, ItemBatch.item_id == item.id, ItemBatch.batch_no == opening.batch_no,
    ).with_for_update())
    batch_values = await validate_custom_fields(
        repo, "batch", batch_custom, existing=batch.custom_fields if batch else None,
    )
    attributes = opening.model_dump(exclude={"qty"})
    if batch is not None:
        if any(getattr(batch, key) != value for key, value in attributes.items()) or batch.custom_fields != batch_values:
            raise HTTPException(422, "Batch already exists with different details. Review the existing batch.")
        return item.id, status, "existing"
    batch = ItemBatch(
        **attributes, branch_id=branch, item_id=item.id, qty_on_hand=0, custom_fields=batch_values,
    )
    repo.add(batch)
    await repo.session.flush()
    change_stock(
        repo, actor, batch, "adjustment_add", opening.qty, reference_type="import",
        reference_id=uuid4(), reason="Opening stock import",
    )
    return item.id, status, "created"


@router.get("/items/template")
async def item_template(repo: Repository, actor: Importer):
    output = StringIO()
    csv.writer(output).writerow([*ITEM_COLUMNS, *BATCH_COLUMNS, *(await definition_columns(repo))])
    return Response(output.getvalue(), media_type="text/csv", headers={
        "Content-Disposition": 'attachment; filename="medicine-import-template.csv"',
    })


@router.post("/items")
async def import_items(file: UploadFile, request: Request, actor: Importer, repo: Repository, preview: bool = False):
    data = await file.read(MAX_FILE_SIZE + 1)
    if len(data) > MAX_FILE_SIZE:
        raise HTTPException(413, "Upload a file of at most 5 MB")
    header, rows = await run_in_threadpool(read_upload, file.filename, data)
    if not rows:
        raise HTTPException(422, "The file contains no medicine rows")

    branch = await lock_branch(repo, actor)
    columns = await definition_columns(repo)
    unknown = set(header) - set(ITEM_COLUMNS) - set(BATCH_COLUMNS) - columns.keys()
    if unknown:
        raise HTTPException(422, f"Unknown columns: {', '.join(sorted(unknown))}")
    preview_transaction = await repo.session.begin_nested() if preview else None
    results = []
    affected = set()
    for number, raw, overflow in rows:
        row = {key: value for key, value in raw.items() if value not in (None, "")}
        result = {"row": number, "item_code": str(row.get("item_code", "")), "brand_name": str(row.get("brand_name", ""))}
        try:
            if overflow:
                raise HTTPException(422, "The row contains more values than the header")
            if any(isinstance(value, str) and value.startswith("=") for value in row.values()):
                raise HTTPException(422, "Replace formulas with values before uploading")
            if any(isinstance(value, str) and "\x00" in value for value in row.values()):
                raise HTTPException(422, "The row contains an invalid null character")
            async with repo.session.begin_nested():
                item_id, status, batch_status = await apply_row(repo, actor, branch, row, columns)
            result.update(status=status, batch_status=batch_status)
            affected.add(item_id)
        except ValidationError as error:
            result.update(status="error", errors=[
                {"field": ".".join(map(str, issue["loc"])), "message": issue["msg"]}
                for issue in error.errors()
            ])
        except HTTPException as error:
            if isinstance(error.detail, dict):
                errors = [
                    {"field": field, "message": message}
                    for field, message in error.detail.get("custom_fields", {}).items()
                ]
            else:
                errors = [{"field": None, "message": error.detail}]
            result.update(status="error", errors=errors)
        except IntegrityError:
            result.update(status="error", errors=[{"field": None, "message": "The row conflicts with existing data"}])
        results.append(result)

    valid = sum(row["status"] != "error" for row in results)
    warnings = []
    if preview_transaction is not None:
        await preview_transaction.rollback()
    elif affected:
        await record_audit_log(
            repo, request, user_id=actor.user_id, action="inventory.import", entity_type="item",
            new_values={"branch_id": branch, "valid_rows": valid, "invalid_rows": len(results) - valid},
        )
        await commit(repo)
        warnings = await after_commit(request, repo, branch, affected)
    return {
        "preview": preview, "valid_rows": valid, "invalid_rows": len(results) - valid,
        "rows": results, "warnings": warnings,
    }
