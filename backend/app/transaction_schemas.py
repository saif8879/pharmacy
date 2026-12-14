from datetime import date
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from app.master_schemas import Code, GstRate
from app.schemas import Input

Money = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
PositiveMoney = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
Quantity = Annotated[int, Field(gt=0, le=2147483647)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
PaymentMode = Literal["cash", "upi", "card", "bank_transfer"]
PartyType = Literal["supplier", "customer"]


class Tender(Input):
    mode: PaymentMode
    amount: PositiveMoney
    external_ref: Annotated[str, Field(max_length=150)] | None = None


class SaleTender(Tender):
    mode: Literal["cash", "upi", "card", "bank_transfer", "credit"]


class PurchaseLineInput(Input):
    item_id: UUID
    batch_no: Code
    expiry_date: date
    qty: Quantity
    cost_rate: Money
    mrp: Money
    sale_rate: Money | None = None
    tax_rate: GstRate | None = None
    batch_custom_fields: dict[str, Any] = Field(default_factory=dict)


class PurchasePatch(Input):
    supplier_id: UUID | None = None
    invoice_no: Code | None = None
    invoice_date: date | None = None
    status: Literal["draft", "completed"] = "draft"
    notes: str | None = None
    custom_fields: dict[str, Any] = Field(default_factory=dict)
    lines: list[PurchaseLineInput] | None = Field(default=None, min_length=1, max_length=200)
    payments: list[Tender] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def check_fields(self):
        for field in self.model_fields_set & {"supplier_id", "invoice_no", "invoice_date", "lines"}:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        if self.status == "draft" and self.payments:
            raise ValueError("Provide payments when completing the purchase")
        return self


class PurchaseCreate(PurchasePatch):
    supplier_id: UUID
    invoice_no: Code
    invoice_date: date
    lines: list[PurchaseLineInput] = Field(min_length=1, max_length=200)


class SaleLineInput(Input):
    batch_id: UUID
    qty: Quantity
    unit_price: Money | None = None
    discount_amount: Money = Decimal("0")
    tax_rate: GstRate | None = None


class SaleCreate(Input):
    status: Literal["held", "completed"] = "completed"
    customer_id: UUID | None = None
    family_member_id: UUID | None = None
    doctor_id: UUID | None = None
    custom_fields: dict[str, Any] = Field(default_factory=dict)
    lines: list[SaleLineInput] = Field(min_length=1, max_length=200)
    payments: list[SaleTender] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def check_payments(self):
        if self.status == "held" and self.payments:
            raise ValueError("Provide payments when completing the sale")
        return self


class ResumeSale(Input):
    payments: list[SaleTender] = Field(default_factory=list, max_length=20)


class ReturnedLine(Input):
    line_id: UUID
    qty: Quantity


class ReturnInput(Input):
    lines: list[ReturnedLine] = Field(min_length=1, max_length=200)
    reason: Reason
    payments: list[Tender] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def unique_lines(self):
        if len({line.line_id for line in self.lines}) != len(self.lines):
            raise ValueError("Return each line at most once in a request")
        return self


class Adjustment(Input):
    batch_id: UUID
    qty: Quantity
    movement_type: Literal["adjustment_add", "adjustment_deduct", "damage_writeoff"]
    reason: Reason


class Settlement(Tender):
    party_type: PartyType
    party_id: UUID
