from __future__ import annotations

from datetime import date

import pandas as pd

from models.document_numbers import require_received_document_number
from models.delivery import DeliveryComponent as ComponentDetails, DeliveryDetails, DeliveryHeader, DeliveryRow, DeliveryReceiptStatus
from repositories.delivery_repository import (
    DELIVERY_COLUMNS, DeliveryComponent, DeliveryRepository, DeliveryStatus,
)


class DeliveryService:
    def __init__(self, repository: DeliveryRepository | None = None) -> None:
        self.repository = repository

    def get_delivery(
        self, *, order_number: str | None, invoice_number: str | None,
    ) -> list[DeliveryDetails]:
        order_number = require_received_document_number(order_number)
        if order_number is None and invoice_number is None:
            raise ValueError("Provide order_number or invoice_number (or both).")
        if self.repository is None:
            raise NotImplementedError("No incoming-delivery repository is configured.")
        rows = self.repository.get_delivery_data(
            order_number=order_number, invoice_number=invoice_number,
        )
        deliveries: dict[str, DeliveryDetails] = {}
        for raw_row in rows:
            row = DeliveryRow.model_validate(raw_row)
            values = row.model_dump()
            header = DeliveryHeader.model_validate(values).model_dump()
            if row.delivery_key not in deliveries:
                deliveries[row.delivery_key] = DeliveryDetails(**header, components=[])
            delivery = deliveries[row.delivery_key]
            if any(getattr(delivery, field) != value for field, value in header.items()):
                raise ValueError("Delivery query returned inconsistent header values for one delivery_key.")
            delivery.components.append(ComponentDetails.model_validate(values))
        result = list(deliveries.values())
        if len(result) == 1:
            delivery = result[0]
            if not delivery.order_number:
                raise ValueError("Receipt-status lookup requires the resolved WE order_number.")
            status_rows = self.repository.get_delivery_status_data(order_number=delivery.order_number)
            self._apply_receipt_status(delivery, status_rows)
        return result

    @staticmethod
    def _apply_receipt_status(delivery: DeliveryDetails, rows: list[dict]) -> None:
        by_sku: dict[str, list[DeliveryReceiptStatus]] = {}
        for row in rows:
            status = DeliveryReceiptStatus.model_validate(row)
            by_sku.setdefault(status.sku, []).append(status)

        def values_for(sku: str) -> dict:
            statuses = by_sku.get(sku, [])
            if not statuses:
                return {"awaiting": None, "finished": None}
            finished = (
                False if any(row.finished is False for row in statuses)
                else None if any(row.finished is None for row in statuses) else True
            )
            awaiting = (
                None if any(row.expecting is None for row in statuses)
                else sum(row.expecting for row in statuses)
            )
            return {"awaiting": awaiting, "finished": finished}

        # Status quantities are per SKU, not per received line. Preserve receipt
        # prices/quantities; repeated WE lines share the same SKU status total.
        components = [
            ComponentDetails.model_validate({**line.model_dump(), **values_for(line.component_sku)})
            for line in delivery.components
        ]
        received_skus = {line.component_sku for line in components}
        for sku, statuses in by_sku.items():
            if sku not in received_skus:
                components.append(ComponentDetails(
                    component_sku=sku, component_name=statuses[0].article_name,
                    quantity=None, currently_in_stock=None, price_per_item=None,
                    price_overall=None, **values_for(sku),
                ))
        delivery.components = components

    def analyze_deliveries(
        self,
        *,
        components: list[DeliveryComponent],
        date_from: date | None,
        date_to: date | None,
        provider: str | None,
        status: DeliveryStatus | None,
        limit: int,
    ) -> tuple[pd.DataFrame, bool]:
        if date_from and date_to and date_from > date_to:
            raise ValueError("date_from cannot be later than date_to")
        if not 1 <= limit <= 10000:
            raise ValueError("limit must be between 1 and 10000")
        if status not in (None, "received", "waiting"):
            raise ValueError("status must be received or waiting")
        if self.repository is None:
            raise NotImplementedError("No incoming-delivery repository is configured.")
        frame = self.repository.analyze_deliveries_data(
            components=components, date_from=date_from, date_to=date_to,
            provider=provider, status=status, max_rows=limit + 1,
        )
        missing = set(DELIVERY_COLUMNS) - set(frame.columns)
        if missing:
            raise ValueError(f"Delivery data is missing columns: {', '.join(sorted(missing))}")
        if not frame["status"].isin(["received", "waiting"]).all():
            raise ValueError("Delivery data must use received/waiting statuses")
        result = frame.loc[:, DELIVERY_COLUMNS].head(limit).copy()
        result["quantity"] = pd.to_numeric(result["quantity"], errors="raise")
        for column in ("price_per_item", "price_overall"):
            result[column] = pd.to_numeric(result[column], errors="raise")
        return result, len(frame) > limit
