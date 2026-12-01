from __future__ import annotations

from datetime import date
from typing import Any, Literal, Protocol

import pandas as pd

DeliveryStatus = Literal["received", "waiting"]
DeliveryComponent = str | dict[str, Any]
DELIVERY_COLUMNS = [
    "delivery_number", "component_sku", "component_name", "provider",
    "delivery_date", "status", "quantity", "price_per_item", "price_overall",
]


class DeliveryRepository(Protocol):
    def get_delivery_data(
        self, *, order_number: str | None, invoice_number: str | None,
    ) -> list[dict[str, Any]]:
        """Return all component lines for matching WE documents as DeliveryRow aliases.

        Reject BE order-number inputs and exclude BE records from invoice matches.
        Awaiting is filled separately from get_delivery_status_data.
        Match order_number exactly and invoice_number against either invoice column.
        If both inputs are present, combine them with AND. Preserve distinct documents
        using delivery_key; never merge by supplier invoice number alone. Do not limit
        or deduplicate component lines. Return [] only for a configured query with no matches.
        """
        ...

    def get_delivery_status_data(self, *, order_number: str) -> list[dict[str, Any]]:
        """Return linked BE component lines for one resolved WE number via LieferBelegNr.

        Aliases: Status, article_name, SKU, expecting. Status 2 is finished and
        overrides expecting to zero; all other known statuses are unfinished.
        Return all lines, including SKUs absent from the received WE document.
        """
        ...

    def analyze_deliveries_data(
        self,
        *,
        components: list[DeliveryComponent],
        date_from: date | None,
        date_to: date | None,
        provider: str | None,
        status: DeliveryStatus | None,
        max_rows: int,
    ) -> pd.DataFrame:
        """Return incoming supplier lines using DELIVERY_COLUMNS, never sales.

        Components use the inventory article filters: strings are partial SKUs,
        dictionaries contain sku/category/item_name or hardware attributes.
        Match any component entry (AND within an entry); all other filters
        combine with AND. Empty components and None values mean no filter.
        Provider matches an exact supplier name. Dates are inclusive:
        delivery_date is BP.Datum (supplier document date), not the actual
        or expected arrival date. Undated rows are
        included only when no date bounds are requested.

        Status waiting means UebernahmeOffen < 0; received means
        UebernahmeOffen >= 0. NULL status values are excluded. Each row represents
        a delivery component line with BP.EditMenge as quantity; the document
        status does not establish a partially received quantity.
        price_per_item is the price of one unit from BP.Einzelpreis.
        price_overall is the total for the units on this component order line
        from BP.Gesamtpreis, not the whole multi-component order. Preserve the
        database total rather than recalculating it from quantity and unit price.
        Missing prices remain null; currency and tax basis are not supplied.
        Sort by delivery_date descending, delivery_number, component_sku,
        quantity before applying max_rows. Return the columns even
        when there are no matching rows.
        """
        ...
