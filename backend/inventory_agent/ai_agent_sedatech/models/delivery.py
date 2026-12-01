from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator


class DeliveryHeader(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

    order_number: str | None
    provider: str | None
    delivery_invoice_number: str | None
    internal_invoice_number: str | None
    price_without_vat: float | None
    price_with_vat: float | None
    expected_delivery_date: datetime | date | None = Field(description="Planned delivery date (BELEG.Liefertermin); also used as delivery_date once finished, per business rule.")


class DeliveryComponent(BaseModel):
    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)

    component_name: str | None
    component_sku: str
    quantity: float | None = Field(ge=0, description="Quantity on the received WE document line.")
    awaiting: float | None = Field(ge=0, description="Outstanding quantity for this SKU across linked order lines; zero when finished. Repeated WE lines for the same SKU share this total.")
    finished: bool | None = None
    currently_in_stock: float | None = Field(description="Current total stock for this SKU, across deliveries.")
    price_per_item: float | None = Field(description="Recorded unit purchase price excluding VAT.")
    price_overall: float | None = Field(description="Recorded line total excluding VAT.")

    @model_validator(mode="before")
    @classmethod
    def normalize_finished_quantity(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("finished") is True:
            return {**data, "awaiting": 0}
        return data

    @model_validator(mode="after")
    def resolve_finished(self) -> "DeliveryComponent":
        if "finished" not in self.model_fields_set:
            self.finished = None if self.awaiting is None else self.awaiting == 0
        return self


class DeliveryReceiptStatus(BaseModel):
    """One linked order line returned by GET_ORDERED_QUERY."""

    model_config = ConfigDict(extra="ignore", allow_inf_nan=False)
    article_name: str | None
    sku: str = Field(alias="SKU", min_length=1)
    status: int | None = Field(alias="Status")
    expecting: float | None = Field(ge=0)

    @model_validator(mode="before")
    @classmethod
    def normalize_finished_quantity(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("Status") in (2, "2"):
            return {**data, "expecting": 0}
        return data

    @property
    def finished(self) -> bool | None:
        return None if self.status is None else self.status == 2


class DeliveryRow(DeliveryHeader, DeliveryComponent):
    """SQL aliases: repeated document header plus exactly one component line."""

    delivery_key: str = Field(min_length=1, description="Stable unique document key; not exposed to the user.")


class DeliveryDetails(DeliveryHeader):
    components: list[DeliveryComponent]

    @model_validator(mode="before")
    @classmethod
    def normalize_finished_components(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("finished") is True:
            return {
                **data,
                "components": [
                    {**(line.model_dump() if isinstance(line, DeliveryComponent) else line),
                     "finished": True, "awaiting": 0}
                    for line in data.get("components", [])
                ],
            }
        return data

    @computed_field
    @property
    def finished(self) -> bool | None:
        if any(line.finished is False for line in self.components):
            return False
        if not self.components or any(line.finished is None for line in self.components):
            return None
        return True

    @computed_field(description="Delivery date for a finished delivery, using the planned date per business rule; otherwise unknown.")
    @property
    def delivery_date(self) -> datetime | date | None:
        return self.expected_delivery_date if self.finished is True else None
