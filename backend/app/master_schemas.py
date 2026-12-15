from decimal import Decimal
from typing import Annotated, Any, ClassVar

from pydantic import Field, StringConstraints, model_validator

from app.schemas import Input, Name, ShortText

Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
SmallCode = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]
Age = Annotated[int, Field(ge=0, le=150)]
Gender = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]
GstRate = Annotated[Decimal, Field(ge=0, le=100, max_digits=5, decimal_places=2)]
ReorderLevel = Annotated[int, Field(ge=0, le=2147483647)]


class MasterInput(Input):
    custom_fields: dict[str, Any] = Field(default_factory=dict)
    non_nullable: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="after")
    def reject_nulls(self):
        for field in self.non_nullable & self.model_fields_set:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class PersonFields(MasterInput):
    age: Age | None = None
    gender: Gender | None = None


class CustomerPatch(PersonFields):
    name: Name | None = None
    family_name: Name | None = None
    phone: ShortText | None = None
    whatsapp_opt_in: bool = False
    address: str | None = None
    non_nullable = frozenset({"name", "phone"})


class CustomerCreate(CustomerPatch):
    name: Name
    phone: ShortText


class FamilyPatch(PersonFields):
    name: Name | None = None
    phone: ShortText | None = None
    relation: ShortText | None = None
    non_nullable = frozenset({"name"})


class FamilyCreate(FamilyPatch):
    name: Name


class SupplierPatch(MasterInput):
    name: Name | None = None
    contact_name: Name | None = None
    phone: ShortText | None = None
    email: Name | None = None
    gst_number: ShortText | None = None
    payment_terms: Code | None = None
    address: str | None = None
    is_active: bool = True
    non_nullable = frozenset({"name"})


class SupplierCreate(SupplierPatch):
    name: Name


class DoctorPatch(MasterInput):
    name: Name | None = None
    phone: ShortText | None = None
    registration_no: Code | None = None
    clinic_name: Name | None = None
    non_nullable = frozenset({"name"})


class DoctorCreate(DoctorPatch):
    name: Name


class ItemPatch(MasterInput):
    item_code: Code | None = None
    barcode: Code | None = None
    brand_name: Name | None = None
    generic_name: Name | None = None
    company_name: Name | None = None
    category: Code | None = None
    schedule: ShortText | None = None
    hsn_code: SmallCode | None = None
    gst_rate: GstRate = Decimal("0")
    reorder_level: ReorderLevel = 10
    rack_location: Code | None = None
    is_active: bool = True
    non_nullable = frozenset({"brand_name"})


class ItemCreate(ItemPatch):
    brand_name: Name


class MasterPage(Input):
    items: list[dict]
    total: int
    limit: int
    offset: int
