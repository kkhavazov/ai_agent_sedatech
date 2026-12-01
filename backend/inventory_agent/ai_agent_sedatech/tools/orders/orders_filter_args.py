from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from models.document_numbers import require_customer_document_number


DocumentType = Literal["D", "L", "R"]
DocumentStatus = Literal["0", "2"]

LifecycleState = Literal[
    "confirmed_workshop",
    "in_production",
    "ready_or_sent",
]


LIFECYCLE_FILTERS = {
    "confirmed_workshop": ("D", "0"),
    "in_production": ("L", "0"),
    "ready_or_sent": ("R", "0"),
}

def resolve_lifecycle_filters(
    *,
    lifecycle_state: LifecycleState | None,
    document_type: DocumentType | None,
    status: DocumentStatus | None,
) -> tuple[DocumentType, DocumentStatus | None]:
    """Resolve explicit stages first; otherwise restrict sales to invoices."""
    if lifecycle_state is not None:
        return LIFECYCLE_FILTERS[lifecycle_state]

    return document_type if document_type is not None else "R", status


class OrderFiltersArguments(BaseModel):
    _customer_document = field_validator("order_number")(require_customer_document_number)

    @model_validator(mode="before")
    @classmethod
    def normalize_empty_strings(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        return {
            key: None if isinstance(value, str) and not value.strip() else value
            for key, value in data.items()
        }
        
    lifecycle_state: LifecycleState | None = Field(
        default=None,
        description=(
            "Current operational lifecycle state. "
            "'confirmed_workshop' maps to D with status 0. "
            "'in_production' maps to L with status 0. "
            "'ready_or_sent' maps to R with status 0. "
            "Use this field for questions about the current state."
        ),
    )

    order_number: str | None = Field(
        default=None,
        description=(
            "Full or partial internal document number (Belegnummer) for filter_orders, "
            "for example RA171165. This input is not the external order_number "
            "returned in results. Not supported by count_orders."
            " BE/WE prefixes belong to incoming deliveries; use get_delivery for WE and ignore BE."
        ),
        min_length=1,
        max_length=50,
    )

    document_type: DocumentType | None = Field(
        default=None,
        description=(
            "Raw database document type. "
            "'D' = confirmed Werkstattschein, "
            "'L' = Lieferschein / production stage, "
            "'R' = Rechnung / final stage. Defaults to R when neither "
            "document_type nor lifecycle_state is supplied."
        ),
    )

    status: DocumentStatus | None = Field(
        default=None,
        description=(
            "Raw status of the selected document stage. "
            "For D and L: 0 means active and 2 means completed. "
            "For R, status normally remains 0. Pass the string '0' or '2'."
        ),
    )

    customer_name: str | None = Field(
        default=None,
        description="Full or partial customer name for filter_orders. Not supported by count_orders.",
        min_length=1,
        max_length=100,
    )

    country: str | None = Field(
        default=None,
        description="Reserved; country filtering is not implemented for filter_orders or count_orders. Omit this field.",
        min_length=1,
        max_length=100,
    )

    address: str | None = Field(
        default=None,
        description="Reserved; address filtering is not implemented for filter_orders or count_orders. Omit this field.",
        min_length=1,
        max_length=100,
    )

    date_from: date | None = Field(
        default=None,
        description=(
            "Earliest document date, inclusive, formatted as YYYY-MM-DD. "
            "Convert European DD.MM.YYYY dates correctly."
        ),
    )

    date_to: date | None = Field(
        default=None,
        description=(
            "Latest document date, inclusive, formatted as YYYY-MM-DD. "
            "Convert European DD.MM.YYYY dates correctly."
        ),
    )

    @model_validator(mode="after")
    def validate_filters(self) -> "OrderFiltersArguments":
        if self.lifecycle_state is not None:
            expected_document_type, expected_status = (
                LIFECYCLE_FILTERS[self.lifecycle_state]
            )

            if (
                self.document_type is not None
                and self.document_type != expected_document_type
            ):
                raise ValueError(
                    f"lifecycle_state={self.lifecycle_state!r} requires "
                    f"document_type={expected_document_type!r}"
                )

            if (
                self.status is not None
                and self.status != expected_status
            ):
                raise ValueError(
                    f"lifecycle_state={self.lifecycle_state!r} requires "
                    f"status={expected_status}"
                )

        if (
            self.date_from is not None
            and self.date_to is not None
            and self.date_from > self.date_to
        ):
            raise ValueError(
                "date_from must be earlier than or equal to date_to"
            )

        return self

