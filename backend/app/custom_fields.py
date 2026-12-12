import math
from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field, StringConstraints, TypeAdapter, ValidationError, model_validator
from redis.exceptions import RedisError

from app.admin import apply_changes, audit_change, commit, lock_tenant
from app.dependencies import Context, Owner, Repository, require_feature
from app.features import tenant_features
from app.medicine_index import reindex_items
from app.models import CustomFieldDefinition, Tenant
from app.repository import TenantRepository
from app.schemas import Input, Output

Entity = Literal["item", "batch", "customer", "family_member", "supplier", "doctor", "sale", "purchase"]
FieldType = Literal["text", "number", "boolean", "date", "select", "multi_select"]
Option = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
FieldLabel = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
FieldKey = Annotated[str, StringConstraints(min_length=1, max_length=100, pattern=r"^[a-z][a-z0-9_]*$")]
CACHE_TTL = 600
router = APIRouter(prefix="/api/v1/custom-fields", tags=["custom fields"])


class DefinitionPatch(Input):
    field_label: FieldLabel | None = None
    field_type: FieldType | None = None
    options: list[Option] = Field(default_factory=list, max_length=200)
    default_value: Any = None
    is_required: bool = False
    is_searchable: bool = False
    show_in_list: bool = False
    display_order: int = Field(default=0, ge=0, le=2147483647)
    is_active: bool = True

    @model_validator(mode="after")
    def reject_null_names(self):
        for field in self.model_fields_set & {"field_label", "field_type"}:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class DefinitionCreate(DefinitionPatch):
    entity_type: Entity
    field_key: FieldKey
    field_label: FieldLabel
    field_type: FieldType


class Definition(Output):
    id: UUID
    entity_type: Entity
    field_key: str
    field_label: str
    field_type: FieldType
    options: list[str]
    default_value: Any
    is_required: bool
    is_searchable: bool
    show_in_list: bool
    display_order: int
    is_active: bool


DEFINITIONS = TypeAdapter(list[Definition])


def cache_key(tenant_id: UUID, entity_type: Entity) -> str:
    return f"cfd:{tenant_id}:{entity_type}"


def definition_query(repo: TenantRepository, entity_type: Entity):
    return repo.select(CustomFieldDefinition).where(
        CustomFieldDefinition.entity_type == entity_type, CustomFieldDefinition.is_active.is_(True),
    ).order_by(CustomFieldDefinition.display_order, CustomFieldDefinition.field_key)


def is_iso_date(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def valid_value(kind: FieldType, value: Any, options: list[str]) -> bool:
    match kind:
        case "text":
            return isinstance(value, str)
        case "number":
            return type(value) is int or (type(value) is float and math.isfinite(value))
        case "boolean":
            return type(value) is bool
        case "date":
            return is_iso_date(value)
        case "select":
            return isinstance(value, str) and value in options
        case "multi_select":
            return isinstance(value, list) and all(isinstance(part, str) and part in options for part in value)


def check_definition(definition: CustomFieldDefinition) -> None:
    if definition.field_type in ("select", "multi_select"):
        if not definition.options or len(set(definition.options)) != len(definition.options):
            raise HTTPException(422, "Select fields require unique, non-empty options")
    elif definition.options:
        raise HTTPException(422, "Options are only permitted for select fields")
    if definition.default_value is not None and not valid_value(
        definition.field_type, definition.default_value, definition.options,
    ):
        raise HTTPException(422, "Invalid custom field default")


async def validate_custom_fields(
    repo: TenantRepository, entity_type: Entity, payload_dict: dict, *, existing: dict | None = None,
) -> dict:
    """Validate master and transaction writes using definitions from the scoped transaction."""
    tenant = await repo.get(Tenant, repo.tenant_id, lock=True)
    if not tenant_features(tenant)["custom_fields_enabled"]:
        if payload_dict:
            raise HTTPException(403, "Custom fields are disabled for this pharmacy")
        return dict(existing or {})
    rows = await repo.session.scalars(definition_query(repo, entity_type))
    definitions = {row.field_key: row for row in rows}
    unknown = payload_dict.keys() - definitions.keys()
    if unknown:
        raise HTTPException(422, {"custom_fields": {key: "Unknown or inactive field" for key in sorted(unknown)}})

    values = {**(existing or {}), **payload_dict}
    errors = {}
    for key, field in definitions.items():
        if key not in values and field.default_value is not None:
            values[key] = field.default_value
        value = values.get(key)
        if value is None or (field.is_required and value in ("", [])):
            if field.is_required:
                errors[key] = "Required field"
            else:
                values.pop(key, None)
        elif not valid_value(field.field_type, value, field.options):
            errors[key] = f"Expected a valid {field.field_type} value"
    if errors:
        raise HTTPException(422, {"custom_fields": errors})
    return values


@router.get("")
async def list_definitions(
    entity_type: Entity, request: Request, repo: Repository, context: Context, include_inactive: bool = False,
) -> list[Definition]:
    if not tenant_features(context.tenant)["custom_fields_enabled"]:
        return []
    if include_inactive:
        if context.role != "owner_admin":
            raise HTTPException(403, "Only owners can list inactive custom fields")
        rows = await repo.session.scalars(repo.select(CustomFieldDefinition).where(
            CustomFieldDefinition.entity_type == entity_type,
        ).order_by(CustomFieldDefinition.display_order, CustomFieldDefinition.field_key))
        return [Definition.model_validate(row) for row in rows]
    redis = request.app.state.redis
    key = cache_key(repo.tenant_id, entity_type)
    try:
        cached = await redis.get(key)
        if cached is not None:
            return DEFINITIONS.validate_json(cached)
    except (RedisError, ValidationError):
        pass

    # Serialize cache fills with definition writes so an old snapshot cannot repopulate an invalidated key.
    await repo.get(Tenant, repo.tenant_id, lock=True)
    rows = await repo.session.scalars(definition_query(repo, entity_type))
    definitions = [Definition.model_validate(row) for row in rows]
    try:
        await redis.set(key, DEFINITIONS.dump_json(definitions), ex=CACHE_TTL)
    except RedisError:
        pass
    return definitions


async def save_definition(
    request: Request, owner: Owner, repo: Repository, field: CustomFieldDefinition, *,
    before: Definition | None = None, action: str,
) -> Definition:
    check_definition(field)
    result = Definition.model_validate(field)
    await audit_change(
        repo, request, owner, action=action, entity_type="custom_field_definition", entity_id=field.id,
        old_values=before.model_dump() if before else None, new_values=result.model_dump(),
    )
    try:
        await request.app.state.redis.delete(cache_key(repo.tenant_id, field.entity_type))
    except RedisError as error:
        raise HTTPException(503, "Custom field cache is unavailable") from error
    await commit(repo)

    if field.entity_type == "item" and searchable_definition_changed(before, result):
        await reindex_items(repo, request.app.state.typesense, saved=True)
    return result


def searchable_definition_changed(before: Definition | None, after: Definition) -> bool:
    def mapping(field: Definition | None):
        if field and field.is_active and field.is_searchable:
            return field.field_type, field.options
        return None

    return mapping(before) != mapping(after)


@router.post("", status_code=201, dependencies=[Depends(require_feature("custom_fields_enabled"))])
async def create_definition(
    payload: DefinitionCreate, request: Request, owner: Owner, repo: Repository,
) -> Definition:
    await lock_tenant(repo, owner)
    field = CustomFieldDefinition(id=uuid4(), **payload.model_dump())
    repo.add(field)
    return await save_definition(request, owner, repo, field, action="custom_field.create")


async def get_definition(repo: TenantRepository, definition_id: UUID) -> CustomFieldDefinition:
    field = await repo.get(CustomFieldDefinition, definition_id)
    if field is None:
        raise HTTPException(404, "Custom field definition not found")
    return field


@router.patch("/{definition_id}", dependencies=[Depends(require_feature("custom_fields_enabled"))])
async def update_definition(
    definition_id: UUID, payload: DefinitionPatch, request: Request, owner: Owner, repo: Repository,
) -> Definition:
    await lock_tenant(repo, owner)
    field = await get_definition(repo, definition_id)
    before = Definition.model_validate(field)
    apply_changes(field, payload.model_dump(exclude_unset=True))
    return await save_definition(request, owner, repo, field, before=before, action="custom_field.update")


@router.delete("/{definition_id}", status_code=204, dependencies=[Depends(require_feature("custom_fields_enabled"))])
async def deactivate_definition(
    definition_id: UUID, request: Request, owner: Owner, repo: Repository,
) -> Response:
    await lock_tenant(repo, owner)
    field = await get_definition(repo, definition_id)
    before = Definition.model_validate(field)
    field.is_active = False
    await save_definition(request, owner, repo, field, before=before, action="custom_field.deactivate")
    return Response(status_code=204)
