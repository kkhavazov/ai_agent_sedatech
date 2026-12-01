from __future__ import annotations

import logging
from datetime import date
from typing import Any, Literal

import pymssql

from models.order import Order, OrderItem
from repositories.order_repository import OrderRepository

logger = logging.getLogger(__name__)

class SqlServerOrderRepository:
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
        self.server = server
        self.user = user
        self.password = password
        self.database = database
        self.tds_version = tds_version
        self.port = port
        self.login_timeout_seconds = login_timeout_seconds
        self.query_timeout_seconds = query_timeout_seconds

    def _connect(self) -> pymssql.Connection:
        return pymssql.connect(
            server=self.server,
            user=self.user,
            password=self.password,
            database=self.database,
            port=self.port,
            tds_version=self.tds_version,
            charset="UTF-8",
            as_dict=True,
            appname="SedatechAIAgent",
            autocommit=True,
            login_timeout=self.login_timeout_seconds,
            timeout=self.query_timeout_seconds,
        )

    def find_by_order_number(self, order_number: str) -> Order | None:
        query = """
            SELECT TOP 1
                t1.Belegnummer,
                t1.Belegtyp,
                t1._TRACKING AS tracking_number,
                t1.IhrAuftrag AS order_number,
                t1.FreierText1 AS tax_number,
                t2.Name AS platform,
                t1.Sprache AS language,
                t1.Status,
                t1.AngelegtAm AS date_created,
                t1.Name,
                t1.Vorname,
                t1._FIRMENNAME AS company_name,
                t1._EMAIL1 AS email,
                t1._MOBILNUMMER AS phone_number,
                t1.EuroBrutto AS selling_price,
                t1.UebernahmeOffen AS production_cost,
                t1.ErloesEuro AS gross_profit,
                t1.Land AS country
            FROM dbo.BELEG AS t1
            LEFT JOIN dbo.MITARBW AS t2 ON t1.Vertreter = t2.Nr
            WHERE t1.Belegnummer = %s
            ORDER BY t1.AngelegtAm DESC
        """

        connection = None
        cursor = None

        try:
            connection = self._connect()
            cursor = connection.cursor()
            cursor.execute(query, (order_number,))
            row = cursor.fetchone()

        except pymssql.Error as exc:
            raise RuntimeError(f"SQL Server query failed: {exc}") from exc

        finally:
            if cursor is not None:
                cursor.close()

            if connection is not None:
                connection.close()

        if row is None:
            return None

        belegtyp = (
            str(row["Belegtyp"]).strip().upper()
            if row.get("Belegtyp") is not None
            else ""
        )

        allowed_item_types = {"D", "L", "R"}

        items: list[OrderItem] = []

        if belegtyp in allowed_item_types:
            items = self.find_pc_config_by_order_number(order_number)

        first_name = (
            str(row["Vorname"]).strip()
            if row.get("Vorname") is not None
            else ""
        )

        last_name = (
            str(row["Name"]).strip()
            if row.get("Name") is not None
            else ""
        )

        customer_name = " ".join(
            part for part in [first_name, last_name] if part
        ) or None

        def optional_text(column: str) -> str | None:
            value = row.get(column)
            return str(value).strip() if value is not None else None

        return Order(
            document_number=str(row["Belegnummer"]).strip(),
            order_number=optional_text("order_number"),
            document_type=belegtyp,
            status=(
                int(row["Status"])
                if row.get("Status") is not None
                else ""
            ),
            date_created=row.get("date_created"),
            customer_name=customer_name,
            country=optional_text("country"),
            selling_price=(
                float(row["selling_price"])
                if row.get("selling_price") is not None else None
            ),
            production_cost=(
                float(row["production_cost"])
                if row.get("production_cost") is not None else None
            ),
            gross_profit=(
                float(row["gross_profit"])
                if row.get("gross_profit") is not None else None
            ),
            tracking_number=optional_text("tracking_number"),
            tax_number=optional_text("tax_number"),
            company_name=optional_text("company_name"),
            email=optional_text("email"),
            phone_number=optional_text("phone_number"),
            language=optional_text("language"),
            platform=optional_text("platform"),
            items=items,
        )
    def filter_orders(
        self,
        *,
        order_number: str | None = None,
        document_type: str | None = None,
        status: int | None = None,
        customer_name: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        sort_order: Literal["newest", "oldest"] = "newest",
        limit: int | None = None,
    ) -> list[Order]:

        safe_limit = max(1, int(limit)) if limit is not None else None
        top_clause = f"TOP ({safe_limit})" if safe_limit is not None else ""

        where_clauses: list[str] = []
        parameters: list[Any] = []

        sort_direction = {
            "newest": "DESC",
            "oldest": "ASC",
        }[sort_order]

        if order_number:
            where_clauses.append("Belegnummer LIKE %s")
            parameters.append(f"%{order_number.strip()}%")

        if document_type is not None:
            where_clauses.append("Belegtyp = %s")
            parameters.append(document_type)

        if status is not None:
            where_clauses.append("Status = %s")
            parameters.append(status)

        if customer_name:
            normalized_name = customer_name.strip()

            where_clauses.append("""
                (
                    LTRIM(RTRIM(
                        ISNULL([Name], '') + ' ' + ISNULL([Vorname], '')
                    )) LIKE %s
                    OR
                    LTRIM(RTRIM(
                        ISNULL([Vorname], '') + ' ' + ISNULL([Name], '')
                    )) LIKE %s
                    OR [Name] LIKE %s
                    OR [Vorname] LIKE %s
                )
            """)

            name_pattern = f"%{normalized_name}%"

            parameters.extend([
                name_pattern,
                name_pattern,
                name_pattern,
                name_pattern,
            ])

        if date_from:
            where_clauses.append("AngelegtAm >= %s")
            parameters.append(date_from)

        if date_to is not None:
            where_clauses.append(
                "AngelegtAm < DATEADD(day, 1, %s)"
            )
            parameters.append(date_to)

        where_sql = ""

        if where_clauses:
            where_sql = "WHERE " + "Vertreter NOT IN ('23', '0', '28') AND PLZ != '10997' AND Vertrag NOT IN (-1) AND Lager = 100 AND Adressnummer != 'K000000' AND " + " AND ".join(where_clauses)

        query = f"""
            SELECT {top_clause}
                Belegnummer AS DocumentNumber,
                IhrAuftrag AS OrderNumber,
                Belegtyp AS DocumentType,
                Status AS OrderStatus,
                AngelegtAm AS CreationDate,
                LTRIM(RTRIM(
                    ISNULL([Name], '') + ' ' + ISNULL([Vorname], '')
                )) AS CustomerName,
                Land AS Country,
                Strasse AS Address,
                EuroBrutto AS selling_price,
                UebernahmeOffen AS production_cost,
                ErloesEuro AS gross_profit
            FROM dbo.BELEG
            {where_sql}
            ORDER BY AngelegtAm {sort_direction}
        """

        connection = None
        cursor = None

        try:
            connection = self._connect()
            cursor = connection.cursor()
            cursor.execute(query, tuple(parameters))

            rows: list[dict[str, Any]] = cursor.fetchall()

        except pymssql.Error as exc:
            logger.exception(
                "Order filter query failed. Filters=%r",
                {
                    "order_number": order_number,
                    "status": status,
                    "customer_name": customer_name,
                    "document_type": document_type,
                    "date_from": date_from,
                    "date_to": date_to,
                    "limit": safe_limit,
                },
            )

            raise RuntimeError(
                f"DATABASE_QUERY_ERROR: {type(exc).__name__}: {exc}"
            ) from exc

        finally:
            if cursor is not None:
                cursor.close()

            if connection is not None:
                connection.close()

        return [
            Order(
                document_number=str(row["DocumentNumber"]).strip(),
                order_number=(
                    str(row["OrderNumber"]).strip()
                    if row.get("OrderNumber") is not None else None
                ),
                document_type=str(row["DocumentType"]),
                status=int(row["OrderStatus"]),
                date_created=row.get("CreationDate"),
                customer_name=(
                    str(row["CustomerName"])
                    if row.get("CustomerName") is not None
                    else None
                ),
                country=str(row["Country"]),
                address=str(row["Address"]),
                selling_price=(
                    float(row["selling_price"])
                    if row.get("selling_price") is not None
                    else None
                ),
                production_cost=(
                    float(row["production_cost"])
                    if row.get("production_cost") is not None
                    else None
                ),
                gross_profit=(
                    float(row["gross_profit"])
                    if row.get("gross_profit") is not None
                    else None
                ),
                items=[],
            )
            for row in rows
        ]
    
    def count_orders(
        self,
        document_type: str | None = None,
        status: int | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> int:
        conditions: list[str] = []
        parameters: list[Any] = []

        if document_type is not None:
            conditions.append("Belegtyp = %s")
            parameters.append(document_type)

        if status is not None:
            conditions.append("Status = %s")
            parameters.append(status)

        if date_from is not None:
            conditions.append("AngelegtAm >= %s")
            parameters.append(date_from)

        if date_to is not None and date_to < date.max:
            conditions.append(
                "AngelegtAm < DATEADD(day, 1, %s)"
            )
            parameters.append(date_to)

        where_clause = ""
        if conditions:
            where_clause = "WHERE " + "Vertreter NOT IN ('23', '0', '28') AND PLZ != '10997' AND Vertrag NOT IN (-1) AND Lager = 100 AND Adressnummer != 'K000000' AND " + " AND ".join(conditions)

        query = f"""
            SELECT COUNT(*) AS OrderCount
            FROM dbo.BELEG
            {where_clause}
        """

        connection = None
        cursor = None

        try:
            connection = self._connect()
            cursor = connection.cursor()
            cursor.execute(query, tuple(parameters))

            row = cursor.fetchone()

            if row is None:
                return 0

            return int(row["OrderCount"])

        except pymssql.Error as exc:
            raise RuntimeError(
                f"SQL Server count query failed: {exc}"
            ) from exc

        finally:
            if cursor is not None:
                cursor.close()

            if connection is not None:
                connection.close()

    def find_pc_config_by_order_number(
        self,
        order_number: str,
    ) -> list[OrderItem]:
        query = """
            SELECT
                Artikelnummer,
                Bezeichnung,
                Menge,
                KalkpreisEuro,
                Zeilentyp
            FROM dbo.BELEGP
            WHERE Belegnummer = %s
            ORDER BY BELEGP_ID;
        """

        connection = None
        cursor = None

        try:
            connection = self._connect()
            cursor = connection.cursor()
            cursor.execute(query, (order_number,))
            rows = cursor.fetchall()

        except pymssql.Error as exc:
            raise RuntimeError(
                f"SQL Server query failed while loading order items: {exc}"
            ) from exc

        finally:
            if cursor is not None:
                cursor.close()

            if connection is not None:
                connection.close()

        if not rows:
            return []

        items: list[OrderItem] = []
        current_computer: OrderItem | None = None

        for row in rows:
            item_type = (
                str(row["Zeilentyp"]).strip().upper()
                if row.get("Zeilentyp") is not None
                else ""
            )

            item = OrderItem(
                sku=(
                    str(row["Artikelnummer"]).strip()
                    if row.get("Artikelnummer") is not None
                    else ""
                ),
                name=(
                    str(row["Bezeichnung"]).strip()
                    if row.get("Bezeichnung") is not None
                    else ""
                ),
                quantity=(
                    int(row["Menge"])
                    if row.get("Menge") is not None
                    else 0
                ),
                price=(
                    float(row["KalkpreisEuro"])
                    if row.get("KalkpreisEuro") is not None
                    else 0.0
                ),
                sub_items=[],
            )

            # H = main PC article
            if item_type == "H":
                current_computer = item
                items.append(current_computer)

            # K = component belonging to the current PC
            elif item_type == "K":
                if current_computer is None:
                    raise RuntimeError(
                        f"Component {item.sku!r} was found before its parent PC "
                        f"in order {order_number!r}."
                    )

                current_computer.sub_items.append(item)

            # Normal standalone article
            else:
                current_computer = None
                items.append(item)

        return items

    def analyze_orders_data(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        document_type: str | None = "R",
        status: int | None = None,
        max_rows: int | None = None,
    ):
        import pandas as pd

        safe_max_rows = max(1, int(max_rows)) if max_rows is not None else None
        top_clause = f"TOP ({safe_max_rows})" if safe_max_rows is not None else ""
        conditions: list[str] = [
            't1.Netto != 0',
            "t1.Vertreter NOT IN ('23', '0', '28') AND t1.PLZ != '10997' AND t1.Vertrag NOT IN (-1) AND t1.Lager = 100"
        ]
        parameters: list[Any] = []

        if document_type is not None:
            conditions.append("t1.Belegtyp = %s")
            parameters.append(document_type)

        if status is not None:
            conditions.append("t1.Status = %s")
            parameters.append(status)
        if date_from is not None:
            conditions.append("t1.AngelegtAm >= %s")
            parameters.append(date_from)

        if date_to is not None and date_to < date.max:
            conditions.append(
                "t1.AngelegtAm < DATEADD(day, 1, %s)"
            )
            parameters.append(date_to)

        where_clause = "WHERE " + " AND ".join(conditions)

        query = f"""
            SELECT {top_clause}
                t1.AngelegtAm AS CreatedAt,
                t1.Adressnummer AS CustomerNumber,
                t1.Belegtyp AS DocumentType,
                t1.Status AS Status,
                t2.Name AS Platform,
                t1.EuroBrutto AS selling_price,
                t1.UebernahmeOffen AS production_cost,
                t1.ErloesEuro AS gross_profit,
                t1.Steuer AS Taxes,
                t1.Land AS Country,
                t1.Plz AS Postcode,
                t1.Ort AS City
            FROM dbo.BELEG as t1
            INNER JOIN dbo.MITARBW AS t2 ON t1.Vertreter = t2.Nr
            {where_clause}
        """

        connection = None
        cursor = None

        try:
            connection = self._connect()
            cursor = connection.cursor()
            cursor.execute(query, tuple(parameters))

            rows = cursor.fetchall() or []
            columns = [
                "CreatedAt", "CustomerNumber", "DocumentType", "Status",
                "Platform", "selling_price", "production_cost", "gross_profit", "Taxes",
                "Country", "Postcode", "City",
            ]
            return pd.DataFrame.from_records(rows, columns=columns)

        except pymssql.Error as exc:
            raise RuntimeError(
                f"SQL Server order analysis query failed: {exc}"
            ) from exc

        finally:
            if cursor is not None:
                cursor.close()

            if connection is not None:
                connection.close()
