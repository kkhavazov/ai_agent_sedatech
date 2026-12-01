from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from models.document_numbers import require_received_document_number
from services.delivery_service import DeliveryService
from tools.registry import ToolDefinition


class GetDeliveryArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    order_number: str | None = Field(
        default=None, min_length=1, max_length=100,
        description="Exact received-delivery document number starting with WE. Use for bare WE IDs too. BE orders are currently ignored.",
    )
    invoice_number: str | None = Field(
        default=None, min_length=1, max_length=100,
        description=(
            "Exact delivery invoice number OR our internal invoice number. Both columns "
            "are searched; preserve leading zeros. If order_number is also supplied, "
            "both filters must match the same delivery."
        ),
    )

    @field_validator("order_number")
    @classmethod
    def normalize_delivery_document(cls, value: str | None) -> str | None:
        return require_received_document_number(value)

    @model_validator(mode="after")
    def require_identifier(self) -> "GetDeliveryArguments":
        if self.order_number is None and self.invoice_number is None:
            raise ValueError("Provide order_number or invoice_number (or both).")
        return self


def build_get_delivery_tool(service: DeliveryService) -> ToolDefinition:
    def get_delivery(order_number: str | None = None, invoice_number: str | None = None) -> dict:
        deliveries = service.get_delivery(order_number=order_number, invoice_number=invoice_number)
        if not deliveries:
            return {"found": False, "message": "No incoming delivery matched the supplied identifiers."}
        if len(deliveries) > 1:
            return {
                "found": False,
                "ambiguous": True,
                "message": "Multiple deliveries matched. Clarify the order and invoice numbers; do not choose one automatically.",
                "matches": [delivery.model_dump(include={
                    "order_number", "provider", "delivery_invoice_number", "internal_invoice_number",
                }) for delivery in deliveries],
            }
        return {"found": True, **deliveries[0].model_dump(mode="json")}

    return ToolDefinition(
        name="get_delivery",
        description=(
            "Look up incoming supplier delivery details by exact order_number or invoice_number. "
            "Only received WE documents are returned. Use this tool even for a bare WE ID. "
            "Direct BE lookups are unsupported; never reroute them to customer tools. "
            "invoice_number matches either the supplier's delivery invoice or our internal invoice; "
            "both are returned. Supplying both inputs requires both to match. "
            "Invoice searches also exclude BE orders. Multiple WE documents require clarification. "
            "Returns provider (supplier company), document totals without/with VAT, "
            "expected_delivery_date (planned date from Liefertermin), delivery_date "
            "(the planned date used as the delivery date when finished, per business rule), "
            "and component lines: SKU/name, received-document quantity, "
            "current SKU stock, and unit and line prices excluding VAT. "
            "Receipt status is read from BE order lines referenced by the WE document's LieferBelegNr using the first "
            "query's returned WE order_number, also when only invoice_number was provided. "
            "Status 2 means finished=true and awaiting=0; other known statuses mean finished=false "
            "and awaiting comes from expecting. Missing status stays unknown. "
            "Overall finished=true means all components are finished: report the delivery as finished. "
            "A planned date of today or in the future does not override completion. "
            "For a finished delivery, report delivery_date; otherwise report only an expected date. "
            "Awaiting is summed per SKU across linked order lines; repeated WE lines share this "
            "SKU total, so never sum it again across repeated SKUs. Components present only in the "
            "status query are included with unknown received quantities, stock, and prices. "
            "If finished is explicitly true in returned data, treat its awaiting quantity as zero "
            "even if a nonzero value is present; a finished delivery has zero awaiting on all its components. "
            "Do not infer order completion from WE quantities or the WE prefix. "
            "Current stock is across all deliveries, not the remaining stock from this delivery. "
            "Keep recorded totals; do not infer VAT rates, currency, missing quantities, or arrival dates. "
            "Use analyze_deliveries to search delivery history by components, supplier, dates or status; "
            "search_item/search_items_skus for stock-only questions; get_order for customer sales. "
            "Explicit incoming-delivery context takes precedence over customer-order ID patterns. "
            "If ambiguous, ask for identifying information. Answer only the requested delivery details; "
            "show the full header and component list only when all details are requested."
        ),
        arguments_model=GetDeliveryArguments,
        handler=get_delivery,
    )
