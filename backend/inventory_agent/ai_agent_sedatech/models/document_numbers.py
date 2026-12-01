from __future__ import annotations


DELIVERY_DOCUMENT_PREFIXES = ("BE", "WE")


def is_delivery_document_number(value: str) -> bool:
    return value.strip().upper().startswith(DELIVERY_DOCUMENT_PREFIXES)


def require_received_document_number(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().upper()
    if normalized.startswith("BE"):
        raise ValueError("BE orders are currently ignored. Use a WE document number or an invoice number.")
    if not normalized.startswith("WE"):
        raise ValueError("Incoming order_number must start with WE; use invoice_number for invoice references.")
    return normalized


def require_customer_document_number(value: str | None) -> str | None:
    if value is not None and is_delivery_document_number(value):
        raise ValueError(
            "BE (ordered) and WE (received) numbers identify incoming supplier "
            "deliveries, not customer orders. Use get_delivery for WE numbers; BE orders are currently ignored."
        )
    return value
