from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd
import pymssql

from repositories.delivery_repository import DELIVERY_COLUMNS, DeliveryComponent, DeliveryStatus
from repositories.sqlserver_item_repository import SqlServerItemRepository
from models.document_numbers import require_received_document_number


# Incoming delivery lookup. An empty query deliberately raises a configuration
# error, rather than reporting that the delivery is absent.
#
# Use pymssql named parameters %(order_number)s and %(invoice_number)s, WITHOUT
# quoting/interpolating them. None disables that filter. Match invoice_number
# against BOTH invoice columns with OR; combine the order and invoice filters
# with AND when both are supplied. Query incoming supplier documents only.
#
# Return one row per component line with ALL aliases in models.delivery.DeliveryRow:
# delivery_key (unique document key, cast to text), order_number, provider,
# delivery_invoice_number, internal_invoice_number, price_without_vat,
# price_with_vat, expected_delivery_date, component_name, component_sku, quantity,
# awaiting, currently_in_stock, price_per_item, price_overall.
# Repeat header values for each line of a document. Liefertermin is planned.
# WE line quantities do not establish remaining order quantities. The service
# fills awaiting/finished from GET_ORDERED_QUERY using the resolved WE number.
#
# See README.md, "Incoming delivery lookup SQL", for field semantics and examples.
GET_DELIVERY_QUERY = """
SELECT
    CAST(BELEG.Belegnummer AS NVARCHAR(100)) AS delivery_key,
    CAST(BELEG.Belegnummer AS NVARCHAR(100)) AS order_number,
    CAST(BELEG.IhrZeichen AS NVARCHAR(255)) AS delivery_invoice_number,
    CAST(BELEG.FreierText1 AS NVARCHAR(255)) AS internal_invoice_number,
    BELEG.Name AS provider,
    BELEG.EuroNetto AS price_without_vat,
    BELEG.EuroBrutto AS price_with_vat,
    BELEG.Datum AS expected_delivery_date,
    BELEGP.Bezeichnung AS component_name,
    BELEGP.Artikelnummer AS component_sku,
    BELEGP.Menge AS quantity,
    CAST(NULL AS DECIMAL(18, 4)) AS awaiting,
    COALESCE(stock.CurrentStock, 0) AS currently_in_stock,
    BELEGP.Einzelpreis AS price_per_item,
    BELEGP.Gesamtpreis AS price_overall
FROM dbo.BELEGP
INNER JOIN dbo.ART
    ON ART.Artikelnummer = BELEGP.Artikelnummer
INNER JOIN dbo.BELEG
    ON BELEGP.Belegnummer = BELEG.Belegnummer
    AND BELEGP.Belegtyp = BELEG.Belegtyp
LEFT JOIN (
    SELECT
        SERIE.Artikelnummer,
        SUM(LAGERP.Bestand) AS CurrentStock
    FROM dbo.LAGERP
    INNER JOIN dbo.SERIE
        ON SERIE.Id = LAGERP.IdSerie
    GROUP BY SERIE.Artikelnummer
) AS stock
    ON stock.Artikelnummer = BELEGP.Artikelnummer
WHERE BELEG.Belegnummer LIKE 'WE%'
    AND BELEGP.Zeilentyp = 'A'
    AND (%(order_number)s IS NULL OR BELEG.Belegnummer = %(order_number)s)
    AND (%(invoice_number)s IS NULL
         OR BELEG.IhrZeichen = %(invoice_number)s
         OR BELEG.FreierText1 = %(invoice_number)s)
ORDER BY BELEGP.AngelegtAm DESC;
"""
GET_ORDERED_QUERY = """
SELECT
    BELEG.Status AS Status,
    BELEGP.Bezeichnung AS article_name,
    BELEGP.Artikelnummer AS SKU,
    BELEGP.EditMenge AS expecting
FROM dbo.BELEGP
INNER JOIN dbo.ART
    ON ART.Artikelnummer = BELEGP.Artikelnummer
INNER JOIN dbo.BELEG
    ON BELEGP.Belegnummer = BELEG.Belegnummer
    AND BELEGP.Belegtyp = BELEG.Belegtyp
WHERE BELEG.Belegnummer LIKE 'BE%'
    AND EXISTS (
        SELECT 1
        FROM dbo.BELEG AS receipt
        WHERE receipt.Belegnummer = %(order_number)s
            AND receipt.Belegnummer LIKE 'WE%'
            AND receipt.LieferBelegNr = BELEG.Belegnummer
    )
    AND BELEGP.Zeilentyp = 'A'
ORDER BY BELEGP.AngelegtAm DESC
"""


# Only generated predicates replace {filters}; all user values are bound via %s.
# BP.Datum is the supplier document date, not a promised or actual arrival date.
# NULL UebernahmeOffen cannot establish either status and is excluded.
ANALYZE_DELIVERIES_QUERY = """
SELECT TOP (%s)
    BP.Belegnummer AS delivery_number,
    BP.Artikelnummer AS component_sku,
    BP.Bezeichnung AS component_name,
    BP.EditMenge AS quantity,
    B.Name AS provider,
    BP.Datum AS delivery_date,
    BP.Einzelpreis AS price_per_item,
    BP.Gesamtpreis AS price_overall,
    CASE WHEN B.UebernahmeOffen < 0 THEN 'waiting'
         WHEN B.UebernahmeOffen >= 0 THEN 'received' END AS status
FROM BELEGP AS BP
LEFT JOIN BELEG AS B
    ON B.Belegnummer = BP.Belegnummer AND B.Belegtyp = BP.Belegtyp
LEFT JOIN ART ON ART.Artikelnummer = BP.Artikelnummer
WHERE BP.Belegtyp = 'B' AND BP.Zeilentyp = 'A'
    AND B.UebernahmeOffen IS NOT NULL
    {filters}
ORDER BY BP.Datum DESC, BP.Belegnummer, BP.Artikelnummer, BP.EditMenge
"""


class SqlServerDeliveryRepository:
    def __init__(
        self,
        server: str,
        user: str,
        password: str,
        database: str,
        tds_version: str = "7.0",
        port: str = "1433",
        login_timeout_seconds: int = 10,
        query_timeout_seconds: int = 30,
    ) -> None:
        self.connection_options = dict(
            server=server, user=user, password=password, database=database,
            tds_version=tds_version, port=port, charset="UTF-8", as_dict=True,
            appname="SedatechAIAgent", autocommit=True,
            login_timeout=login_timeout_seconds, timeout=query_timeout_seconds,
        )

    def _connect(self):
        return pymssql.connect(**self.connection_options)

    def get_delivery_data(
        self, *, order_number: str | None, invoice_number: str | None,
    ) -> list[dict[str, Any]]:
        order_number = require_received_document_number(order_number)
        if order_number is None and invoice_number is None:
            raise ValueError("Provide order_number or invoice_number (or both).")
        if not GET_DELIVERY_QUERY.strip():
            raise NotImplementedError(
                "Incoming delivery lookup SQL is not configured. Fill in "
                "GET_DELIVERY_QUERY in sqlserver_delivery_repository.py."
            )
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(GET_DELIVERY_QUERY, {
                    "order_number": order_number, "invoice_number": invoice_number,
                })
                return cursor.fetchall()

    def get_delivery_status_data(self, *, order_number: str) -> list[dict[str, Any]]:
        order_number = require_received_document_number(order_number)
        if not order_number:
            raise ValueError("A resolved WE document number is required for receipt status.")
        if not GET_ORDERED_QUERY.strip():
            raise NotImplementedError(
                "Delivery receipt-status SQL is not configured. Fill in GET_ORDERED_QUERY "
                "in sqlserver_delivery_repository.py."
            )
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(GET_ORDERED_QUERY, {"order_number": order_number})
                return cursor.fetchall()

    @staticmethod
    def _build_component_filters(
        components: list[DeliveryComponent],
    ) -> tuple[list[str], list[Any]]:
        alternatives: list[str] = []
        parameters: list[Any] = []
        for component in components:
            arguments = {"sku": component} if isinstance(component, str) else component
            filters, values = SqlServerItemRepository._build_article_filters(**arguments)
            if not filters:
                raise ValueError("Each component must include an article filter")
            alternatives.append("(" + " AND ".join(filters) + ")")
            parameters.extend(values)
        filters = ["(" + " OR ".join(alternatives) + ")"] if alternatives else []
        return filters, parameters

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
        if not ANALYZE_DELIVERIES_QUERY.strip():
            raise NotImplementedError(
                "Delivery analysis SQL is not configured. Fill in "
                "ANALYZE_DELIVERIES_QUERY in sqlserver_delivery_repository.py."
            )
        if date_from and date_to and date_from > date_to:
            raise ValueError("date_from cannot be later than date_to")
        if not 1 <= max_rows <= 10001:
            raise ValueError("max_rows must be between 1 and 10001")
        if status not in (None, "received", "waiting"):
            raise ValueError("status must be received or waiting")
        filters, parameters = self._build_component_filters(components)
        if status == "waiting":
            filters.append("B.UebernahmeOffen < 0")
        elif status == "received":
            filters.append("B.UebernahmeOffen >= 0")
        if date_from is not None:
            filters.append("BP.Datum >= %s")
            parameters.append(date_from)
        if date_to is not None:
            filters.append("BP.Datum < DATEADD(day, 1, %s)")
            parameters.append(date_to)
        if provider is not None:
            filters.append("B.Name = %s")
            parameters.append(provider)
        query = ANALYZE_DELIVERIES_QUERY.format(
            filters="AND " + " AND ".join(filters) if filters else "",
        )
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(query, tuple([max_rows, *parameters]))
                rows = cursor.fetchmany(max_rows)
        return pd.DataFrame.from_records(rows) if rows else pd.DataFrame(columns=DELIVERY_COLUMNS)
