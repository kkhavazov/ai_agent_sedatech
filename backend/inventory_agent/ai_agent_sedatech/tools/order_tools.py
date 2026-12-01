from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from models.document_numbers import require_customer_document_number
from models.order import OrderItem
from services.order_service import OrderService
from tools.registry import ToolDefinition

from tools.orders.interpret_order_state import interpret_order_state


class GetOrderArguments(BaseModel):
    _customer_document = field_validator("order_number")(require_customer_document_number)

    order_number: str = Field(
        min_length=1,
        max_length=50,
        description=(
            "The exact internal document number (Belegnummer), such as RA171165 "
            "(two letters followed by six digits). The input retains the name "
            "order_number for compatibility; pass document_number from tool results, "
            "not the external order_number or tracking_number. Use this lookup "
            "even when only the document ID is provided, unless incoming supplier "
            "delivery context requires get_delivery. BE (ordered) and WE (received) "
            "prefixes always belong to incoming deliveries; use get_delivery for WE and ignore BE."
        ),
    )


def build_get_order_tool(service: OrderService) -> ToolDefinition:
    def serialize_item(item: OrderItem) -> dict:
        return {
            "sku": item.sku,
            "name": item.name,
            "quantity": item.quantity,
            "price": item.price,
            "components": [
                serialize_item(component)
                for component in item.sub_items
            ],
        }

    def get_order(order_number: str) -> dict:
        order = service.get_order(order_number)

        if order is None:
            return {
                "success": True,
                "found": False,
                "document_number": order_number,
                "message": "No order was found with this order number.",
            }

        interpreted_state = interpret_order_state(
            document_type=order.document_type,
            status=order.status,
        )

        return {
            "success": True,
            "found": True,
            "document_number": order.document_number,
            "order_number": order.order_number,
            "document_type": order.document_type,
            "status": order.status,
            **interpreted_state,
            "date": order.date,
            "date_created": order.date_created,
            "customer_name": order.customer_name,
            "country": order.country,
            "final_price": order.final_price,
            "selling_price": order.selling_price,
            "production_cost": order.production_cost,
            "gross_profit": order.gross_profit,
            "tracking_number": order.tracking_number,
            "tax_number": order.tax_number,
            "company_name": order.company_name,
            "email": order.email,
            "phone_number": order.phone_number,
            "language": order.language,
            "platform": order.platform,
            "items": [
                serialize_item(item)
                for item in order.items
            ],
        }

    return ToolDefinition(
        name="get_order",
        description=(
            "Retrieve a customer sales order by its exact internal document number, including its current "
            "status, date, customer information, ordered computers, standalone items, "
            "and the components installed in each computer. Use this tool for an ID "
            "of two letters followed by six digits (e.g. RA171165), including a bare ID. "
            "Exception: BE (ordered) and WE (received) prefixes are incoming supplier "
            "documents: WE uses get_delivery even for a bare ID; BE orders are currently ignored. "
            "For explicit incoming supplier order/invoice lookups use get_delivery, "
            "even when the identifier matches this pattern. "
            "document_number is the internal Belegnummer used for lookups and PC items. "
            "order_number is the external customer/platform order reference (IhrAuftrag), "
            "returned as text or null. It is not a document lookup key. "
            "tracking_number comes from _TRACKING and identifies a delivery for shipment tracking. "
            "tax_number is the VAT identification number (USt-IdNr.). "
            "platform is the sales channel the order came from, such as Amazon "
            "or the website, and is text or null when unknown. "
            "selling_price is the gross selling price in EUR; final_price is its legacy alias. "
            "production_cost and gross_profit are the recorded order totals, or null when unknown. "
            "date_created is the creation date of the returned order/document; "
            "for document_type R it is the date it was sent. date is a legacy alias. "
            "This is not a confirmed delivery date. A tracking number alone does "
            "not establish delivery progress. "
            "tax_number, tracking_number, company_name, email, phone_number and "
            "language are text or null; preserve leading zeros and treat null as unknown."
        ),
        arguments_model=GetOrderArguments,
        handler=get_order,
    )
